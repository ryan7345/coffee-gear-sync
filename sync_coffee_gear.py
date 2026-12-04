import os
import json
import urllib.parse
import requests
from pydantic import BaseModel, Field
from google import genai
from google.genai import types
from supabase import create_client, Client

SCRAPECREATORS_API_KEY = (os.environ.get("SCRAPECREATORS_API_KEY") or "").strip()
GEMINI_API_KEY = (os.environ.get("GEMINI_API_KEY") or "").strip()
SUPABASE_URL = (os.environ.get("SUPABASE_URL") or "").strip()
SUPABASE_SERVICE_KEY = (os.environ.get("SUPABASE_SERVICE_KEY") or "").strip()
SHOPEE_AFFILIATE_PARAMS = (os.environ.get("SHOPEE_AFFILIATE_PARAMS") or "").strip()

if not SCRAPECREATORS_API_KEY:
    raise ValueError("缺少 SCRAPECREATORS_API_KEY，請至 GitHub Secrets 確認設定！")

gemini_client = genai.Client(api_key=GEMINI_API_KEY)
supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

API_HOST = "https://" + "api." + "scrapecreators" + ".com/v1/youtube"

class CoffeeGearInfo(BaseModel):
    is_coffee_gear_review: bool = Field(
        description="這部影片是否為具體的咖啡器材評測或開箱？若只是純拉花教學、咖啡廳Vlog或無關內容請填 False"
    )
    name: str = Field(description="器材完整型號名稱，保留英文型號，例如: 'Timemore Sculptor 064S'")
    brand: str = Field(
        description="品牌名稱，若屬於以下五大品牌請務必統一使用此標準名稱: '1Zpresso'、'Timemore 泰摩'、'Fellow'、'Flair'、'Acaia'；其他品牌則輸出英文或常見中文品牌名"
    )
    category: str = Field(
        description="只能從以下選項擇一: '手搖磨豆機', '電動磨豆機', '手沖與溫控壺', '手動義式機', '咖啡電子秤', '義式機與配件'"
    )
    price_range: str = Field(description="預估價格區間，例如: '約 NT$18,000 - $22,000'")
    specs: list[str] = Field(description="3到5個核心硬體規格標籤，繁體中文")
    summary: str = Field(description="100字以內的繁體中文評測重點摘要")
    pros: list[str] = Field(description="3個主要優點（繁體中文）")
    cons: list[str] = Field(description="2到3個主要缺點或購買前注意事項（繁體中文）")
    shopee_search_keyword: str = Field(description="最適合在台灣蝦皮搜尋此商品的精簡關鍵字")

def search_youtube_videos(query: str, max_results: int = 3) -> list[dict]:
    url = API_HOST + "/search"
    headers = {
        "x-api-key": SCRAPECREATORS_API_KEY,
        "Accept": "application/json",
    }
    params = {"query": query}

    resp = requests.get(url, headers=headers, params=params, timeout=30)
    print(f"📡 搜尋 API 狀態碼: {resp.status_code}")

    if resp.status_code != 200 or not resp.text.strip():
        print(f"⚠️ API 回傳異常: {resp.text[:200]}")
        return []

    data = resp.json()
    videos = data.get("videos") or data.get("items") or []
    print(f"🎬 找到 {len(videos)} 部相關影片")
    return videos[:max_results]

def get_video_transcript(video_url: str) -> str:
    url = API_HOST + "/video/transcript"
    headers = {
        "x-api-key": SCRAPECREATORS_API_KEY,
        "Accept": "application/json",
    }
    params = {"url": video_url}

    resp = requests.get(url, headers=headers, params=params, timeout=30)
    if resp.status_code != 200 or not resp.text.strip():
        return ""

    data = resp.json()
    transcript_text = data.get("transcript_only_text") or ""
    if not transcript_text and isinstance(data.get("transcript"), list):
        transcript_text = " ".join([item.get("text", "") for item in data["transcript"]])

    return transcript_text[:6000]

def build_shopee_fallback_url(keyword: str) -> str:
    encoded_kw = urllib.parse.quote(keyword)
    base_url = "".join(["https://", "shopee.tw", "/search?keyword="]) + encoded_kw
    if SHOPEE_AFFILIATE_PARAMS:
        yt_prefix = "https://" + "www." + "youtube" + ".com/watch?v="
    return base_url

def run_sync(search_queries: list[str]):
    yt_prefix = "".join(["https://", "://youtube.com", "/watch?v="])
    for query in search_queries:
        print(f"🔍 正在搜尋關鍵字: {query}")
        videos = search_youtube_videos(query, max_results=4)

        for v in videos:
            video_url = v.get("url") or (yt_prefix + str(v.get("id")) if v.get("id") else None)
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
            請分析以下 YouTube 咖啡器材影片的標題與逐字稿，萃取出結構化的繁體中文器材情報。
            影片標題: {video_title}
            影片逐字稿節錄:
            {transcript}
            """

            try:
                ai_resp = gemini_client.models.generate_content(
                    model="gemini-3.5-flash-lite",
                    contents=prompt,
                    config=types.GenerateContentConfig(
                        response_mime_type="application/json",
                        response_schema=CoffeeGearInfo,
                        temperature=0.2,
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

if __name__ == "__main__":
    QUERIES = [
        # --- 台灣 / 繁體中文在地實測（蝦皮現貨度最高） ---
        "磨豆機 開箱 評測 2026",
        "1Zpresso Timemore 磨豆機 評測",
        "手沖咖啡 器材 電子秤 開箱 推薦",
        "家用 義式咖啡機 評測 推薦",
        # --- 全球英文首發深度評測（搶先掌握最新型號） ---
        "1Zpresso Timemore Fellow grinder review 2026",
        "Flair Acaia coffee gear review 2026",
        "best espresso machine coffee grinder 2026",
    ]
    run_sync(QUERIES)
