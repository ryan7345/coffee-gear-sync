import os
import json
import urllib.parse
from datetime import datetime, timezone
import requests
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from supabase import create_client, Client

# ==========================================
# 1. 環境變數設定 (對應 GitHub Secrets)
# ==========================================
SCRAPECREATORS_API_KEY = os.environ.get("SCRAPECREATORS_API_KEY")
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY")
SHOPEE_AFFILIATE_PARAMS = os.environ.get("SHOPEE_AFFILIATE_PARAMS", "")

# 安全組合網域前綴，避免網址解析異常
PROTOCOL_HTTPS = "https" + "://"
PROTOCOL_HTTP = "http" + "://"
SC_HOST = "api." + "scrapecreators." + "com"
YT_HOST = "www." + "youtube." + "com"
SHOPEE_HOST = "shopee." + "tw"
SITE_HOST = "coffee-tw." + "lovable." + "app"
SITEMAP_NS = PROTOCOL_HTTP + "www." + "sitemaps." + "org/schemas/sitemap/0.9"

# 初始化客戶端
gemini_client = genai.Client(api_key=GEMINI_API_KEY)
supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# ==========================================
# 2. 定義 Gemini 結構化輸出格式 (支援烘豆機、濾紙與深度評測大意)
# ==========================================
class CoffeeGearInfo(BaseModel):
    is_coffee_gear_review: bool = Field(
        description="這部影片是否為具體的咖啡器材、烘豆機、色度儀或濾紙耗材的評測、實測或開箱？若只是純拉花教學、咖啡廳Vlog或無關內容請填 False"
    )
    name: str = Field(description="器材完整型號名稱，保留英文型號，例如: 'Lighttells CM-200 咖啡焦糖化分析儀'、'Kaffelogic Nano 7E' 或 'Cafec 淺焙專用濾紙'")
    brand: str = Field(description="品牌名稱，例如: 'Lighttells 萊特斯'、'Kaffelogic'、'Timemore 泰摩'、'Cafec 三洋產業'")
    category: str = Field(description="只能從以下五選一: '磨豆機', '義式機', '手沖器材', '烘豆機', '咖啡配件'（濾紙、色度儀與消耗品請歸類在 '咖啡配件'，家用烘豆機請歸類在 '烘豆機'）")
    price_range: str = Field(description="預估價格區間（請換算或標註台幣約略區間或美金，例如: '約 NT$25,000 - $32,000' 或 '約 NT$180 - $250'）")
    specs: list[str] = Field(description="3到5個核心硬體或材質規格標籤，繁體中文，例如: ['200g 烘焙容量', '熱風式智慧控溫', '支援電腦曲線編輯'] 或 ['麻纖維材質', '無漂白紙漿', '01/02 錐形適用']")
    summary: str = Field(
        description=(
            "請撰寫 300 到 450 字的繁體中文深度評測大意（請使用換行符號 \\n\\n 分成三個自然段，不要使用 Markdown 符號如 ** 或 #）：\n"
            "第一段【產品定位與設計亮點】：說明這台器材或耗材的核心設計、做工材質與主要賣點。\n"
            "第二段【實測表現與風味體驗】：總結 YouTuber 實際測試的烘焙均勻度、流速控制、數據精準度或咖啡風味表現。\n"
            "第三段【總結與適合族群】：分析它的性價比，並明確建議最適合哪種類型的咖啡玩家或自烘族群入手。"
        )
    )
    pros: list[str] = Field(description="3到4個主要優點（繁體中文，每點具體說明原因）")
    cons: list[str] = Field(description="2到3個主要缺點或購買前注意事項（繁體中文）")
    shopee_search_keyword: str = Field(description="最適合在台灣蝦皮搜尋此商品的精簡關鍵字，例如: 'Lighttells CM-200'、'Kaffelogic Nano 7E 烘豆機' 或 'Cafec 濾紙'")

# ==========================================
# 3. ScrapeCreators API 呼叫函數
# ==========================================
def search_youtube_videos(query: str, max_results: int = 4) -> list[dict]:
    url = f"{PROTOCOL_HTTPS}{SC_HOST}/v1/youtube/search"
    headers = {
        "x-api-key": SCRAPECREATORS_API_KEY,
        "Accept": "application/json",
    }
    params = {"query": query}

    resp = requests.get(url, headers=headers, params=params, timeout=30)
    print(f"📡 API 狀態碼: {resp.status_code}")

    if resp.status_code != 200 or not resp.text.strip():
        print(f"⚠️ ScrapeCreators 回傳異常，內容為: {resp.text[:300]}")
        return []

    try:
        data = resp.json()
    except Exception as e:
        print(f"⚠️ JSON 解析失敗 ({e})，原始回應: {resp.text[:300]}")
        return []

    videos = data.get("videos") or data.get("items") or []
    return videos[:max_results]

def get_video_transcript(video_url: str) -> str:
    url = f"{PROTOCOL_HTTPS}{SC_HOST}/v1/youtube/video/transcript"
    headers = {
        "x-api-key": SCRAPECREATORS_API_KEY,
        "Accept": "application/json",
    }
    params = {"url": video_url}

    resp = requests.get(url, headers=headers, params=params, timeout=30)
    if resp.status_code != 200 or not resp.text.strip():
        return ""

    try:
        data = resp.json()
    except Exception:
        return ""

    transcript_text = data.get("transcript_only_text") or ""
    if not transcript_text and isinstance(data.get("transcript"), list):
        transcript_text = " ".join([item.get("text", "") for item in data["transcript"]])

    return transcript_text[:10000]

# ==========================================
# 4. 生成蝦皮分潤備援搜尋網址
# ==========================================
def build_shopee_fallback_url(keyword: str) -> str:
    encoded_kw = urllib.parse.quote(keyword)
    base_url = f"{PROTOCOL_HTTPS}{SHOPEE_HOST}/search?keyword={encoded_kw}"
    if SHOPEE_AFFILIATE_PARAMS:
        return f"{base_url}&{SHOPEE_AFFILIATE_PARAMS.lstrip('&?')}"
    return base_url

# ==========================================
# 5. 主抓取與寫入流程
# ==========================================
def run_sync(search_queries: list[str]):
    for query in search_queries:
        print(f"🔍 正在搜尋關鍵字: {query}")
        videos = search_youtube_videos(query, max_results=4)

        for v in videos:
            vid = v.get("id")
            video_url = v.get("url") or (f"{PROTOCOL_HTTPS}{YT_HOST}/watch?v={vid}" if vid else None)
            video_title = v.get("title", "")
            thumbnail_url = v.get("thumbnail") or (v.get("thumbnails", [{}])[0].get("url") if v.get("thumbnails") else "")

            if not video_url:
                continue

            existing = supabase.table("coffee_gear").select("id").eq("video_url", video_url).execute()
            if existing.data:
                print(f"⏭️ 已存在，跳過: {video_title}")
                continue

            print(f"📥 抓取逐字稿: {video_title}")
            transcript = get_video_transcript(video_url)
            if len(transcript) < 100:
                print(f"⚠️ 逐字稿過短或無字幕，跳過: {video_title}")
                continue

            prompt = f"""
            你是一位專業的精品咖啡器材評測編輯。請根據以下 YouTube 影片的標題與逐字稿，撰寫一份詳盡的繁體中文器材評測報告。

            【重要字數與格式要求】
            `summary`（AI 評測重點大意）**必須寫滿 350 到 500 個繁體中文字**，嚴禁一兩句話帶過！請務必使用兩個換行符號（\\n\\n）分成以下三個完整段落（不要使用 ** 或 # 等 Markdown 符號）：
            第一段（約 120 字）：說明器材的設計定位、外觀工藝、核心硬體規格與主打賣點。
            第二段（約 150 字）：詳細描述 YouTuber 實際測試的萃取/研磨/烘焙表現、風味口感、操作手感與優缺點細節。
            第三段（約 100 字）：總結性價比，並明確建議最適合哪種類型的咖啡玩家或沖煮習慣入手。

            影片標題: {video_title}
            影片逐字稿內容:
            {transcript}
            """


            try:
                ai_resp = gemini_client.models.generate_content(
                    model="gemini-3.5-flash-lite",
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=CoffeeGearInfo,
                    ),
                )
                gear_data = json.loads(ai_resp.text)

                if not gear_data.get("is_coffee_gear_review"):
                    print(f"🚫 非器材評測影片，跳過: {video_title}")
                    continue

                shopee_url = build_shopee_fallback_url(gear_data["shopee_search_keyword"])
                row = {
                    "name": gear_data["name"],
                    "brand": gear_data["brand"],
                    "category": gear_data["category"],
                    "price_range": gear_data["price_range"],
                    "specs": gear_data["specs"],
                    "summary": gear_data["summary"],
                    "pros": gear_data["pros"],
                    "cons": gear_data["cons"],
                    "video_title": video_title,
                    "video_url": video_url,
                    "thumbnail_url": thumbnail_url,
                    "shopee_url": shopee_url,
                    "shopee_promo_text": "搜尋蝦皮現貨 / 比價",
                }

                supabase.table("coffee_gear").upsert(row, on_conflict="video_url").execute()
                print(f"✅ 成功寫入看板: {gear_data['name']} ({gear_data['category']})")

            except Exception as e:
                print(f"❌ 處理失敗 ({video_title}): {e}")

# ==========================================
# 6. 生成並上傳最新 sitemap.xml 至 Supabase Storage
# ==========================================
def generate_and_upload_sitemap():
    print("🗺️ 正在生成最新 sitemap.xml...")
    base_url = f"{PROTOCOL_HTTPS}{SITE_HOST}"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    response = supabase.table("coffee_gear").select("id, created_at").order("created_at", desc=True).execute()
    items = response.data or []

    urls = [
        f"  <url><loc>{base_url}/</loc><lastmod>{today}</lastmod><priority>1.0</priority></url>",
        f"  <url><loc>{base_url}/articles</loc><lastmod>{today}</lastmod><priority>0.9</priority></url>",
    ]

    for item in items:
        gear_id = item["id"]
        lastmod = item["created_at"][:10] if item.get("created_at") else today
        urls.append(
            f"  <url><loc>{base_url}/coffee-gear/{gear_id}</loc><lastmod>{lastmod}</lastmod><priority>0.8</priority></url>"
        )

    sitemap_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        f'<urlset xmlns="{SITEMAP_NS}">\n'
        + "\n".join(urls)
        + "\n</urlset>"
    )

    supabase.storage.from_("seo").upload(
        path="sitemap.xml",
        file=sitemap_xml.encode("utf-8"),
        file_options={"content-type": "application/xml", "upsert": "true"},
    )
    print(f"✅ Sitemap 更新完成，共收錄 {len(urls)} 個頁面！")

if __name__ == "__main__":
    QUERIES = [
        "Lighttells CM-200 review",
        "Kaffelogic Nano 7E coffee roaster review",
        "home coffee roaster review 2026",
        "pour over coffee filter paper comparison review",
    ]
    run_sync(QUERIES)
    generate_and_upload_sitemap()
