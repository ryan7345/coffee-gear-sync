import os
import json
import time
import random
from datetime import datetime, timezone
from pydantic import BaseModel, Field
from google import genai
from google.genai import errors, types
from supabase import create_client, Client

# 1. 讀取環境變數
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY")
SUPABASE_URL = os.environ.get("SUPABASE_URL")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY")

PROTOCOL_HTTPS = "https" + "://"
PROTOCOL_HTTP = "http" + "://"
SITE_HOST = "coffee-tw." + "lovable." + "app"
SITEMAP_NS = PROTOCOL_HTTP + "www." + "sitemaps." + "org/schemas/sitemap/0.9"

MODEL_CHAIN = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.8-flash",
]
RETRYABLE_CODES = {429, 500, 503, 504}

gemini_client = genai.Client(api_key=GEMINI_API_KEY)
supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# 2. 定義文章結構化輸出格式
class SeoArticle(BaseModel):
    title: str = Field(description="吸引台灣咖啡玩家點擊的 SEO 文章標題，包含年份 2026 與核心關鍵字，例如: '2026 最新家用磨豆機推薦評比：4 款熱門單劑量磨豆機規格與優缺點全解析'")
    slug: str = Field(description="全英文小寫與連字號組成的網址代稱，必須獨特，例如: '2026-home-coffee-grinder-buying-guide-vol1'")
    excerpt: str = Field(description="120字以內的文章精華導讀，適合放在文章列表卡片與 Google 搜尋結果摘要")
    content: str = Field(
        description=(
            "請撰寫 1000 到 1500 字的繁體中文專業咖啡器材選購指南（使用標準 Markdown 格式，包含 ## 二級標題、### 三級標題與項目符號）：\n"
            "1. 開頭痛點共鳴：點出台灣咖啡玩家在挑選此類器材時最常遇到的困擾。\n"
            "2. 選購核心指標教學：教讀者看懂關鍵規格（如刀盤材質、控溫結構、流速影響等）。\n"
            "3. 各款器材深度點評與對比：逐一分析提供的這幾台器材各自適合什麼沖煮習慣、預算帶與真實優缺點。\n"
            "4. 最終總結建議：給出明確的「如果你是XX型玩家，建議直接選哪一台」的購買結論。"
        )
    )

def call_gemini_with_fallback(prompt: str, config: types.GenerateContentConfig):
    last_err = None
    for model in MODEL_CHAIN:
        for attempt in range(1, 4):
            try:
                print(f"🤖 呼叫模型 {model}（第 {attempt}/3 次）...")
                return gemini_client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=config,
                )
            except errors.APIError as exc:
                last_err = exc
                if exc.code == 404:
                    print(f"⚠️ 模型 {model} 無法使用（404），切換下一個備援模型...")
                    break
                if exc.code in RETRYABLE_CODES:
                    if attempt < 3:
                        wait_sec = min(15.0, (2 ** attempt) + random.uniform(0.5, 2.0))
                        print(f"⏳ 模型 {model} 回傳 {exc.code}，等待 {wait_sec:.1f} 秒後重試...")
                        time.sleep(wait_sec)
                        continue
                    print(f"⚠️ 模型 {model} 連續 {exc.code}，切換下一個備援模型...")
                    break
                raise
    raise last_err

def generate_seo_article():
    categories = ["磨豆機", "義式機", "手沖器材", "烘豆機", "咖啡配件"]
    random.shuffle(categories)

    selected_category = None
    gears = []

    for cat in categories:
        res = (
            supabase.table("coffee_gear")
            .select("id, name, brand, category, price_range, specs, summary, pros, cons, thumbnail_url")
            .eq("category", cat)
            .order("created_at", desc=True)
            .limit(4)
            .execute()
        )
        if res.data and len(res.data) >= 2:
            selected_category = cat
            gears = res.data
            break

    if not gears:
        print("⚠️ 資料庫中尚無足夠的同類別器材可生成對比文章，結束執行。")
        return

    print(f"✍️ 正在為類別【{selected_category}】生成深度選購指南（共參考 {len(gears)} 台器材）...")

    gear_context = json.dumps(gears, ensure_ascii=False, indent=2)
    today_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    prompt = f"""
    你是一位台灣資深精品咖啡器材評測主編。請根據以下資料庫中真實收錄的【{selected_category}】器材資料，撰寫一篇高轉換率、具備深度選購價值的繁體中文比較指南文章。
    請注意：slug 請加上日期後綴 '-{today_tag}' 以確保網址絕對不重複。
    
    參考器材資料：
    {gear_context}
    """

    config = types.GenerateContentConfig(
        response_mime_type="application/json",
        response_schema=SeoArticle,
    )
    ai_resp = call_gemini_with_fallback(prompt, config)

    if getattr(ai_resp, "parsed", None) is not None:
        article_data = ai_resp.parsed.model_dump()
    else:
        article_data = json.loads(ai_resp.text)

    related_ids = [g["id"] for g in gears]
    cover_img = gears[0].get("thumbnail_url") or ""

    row = {
        "title": article_data["title"],
        "slug": article_data["slug"],
        "category": selected_category,
        "excerpt": article_data["excerpt"],
        "content": article_data["content"],
        "cover_image": cover_img,
        "related_gear_ids": related_ids,
    }

    supabase.table("articles").upsert(row, on_conflict="slug").execute()
    print(f"✅ 成功發布深度文章：{article_data['title']}")

    update_full_sitemap()

def update_full_sitemap():
    print("🗺️ 正在更新包含文章的完整 sitemap.xml...")
    base_url = f"{PROTOCOL_HTTPS}{SITE_HOST}"
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")

    gears = supabase.table("coffee_gear").select("id, created_at").order("created_at", desc=True).execute().data or []
    articles = supabase.table("articles").select("slug, created_at").order("created_at", desc=True).execute().data or []

    urls = [
        f"  <url><loc>{base_url}/</loc><lastmod>{today}</lastmod><priority>1.0</priority></url>",
        f"  <url><loc>{base_url}/articles</loc><lastmod>{today}</lastmod><priority>0.9</priority></url>",
    ]

    for g in gears:
        lastmod = g["created_at"][:10] if g.get("created_at") else today
        urls.append(f"  <url><loc>{base_url}/coffee-gear/{g['id']}</loc><lastmod>{lastmod}</lastmod><priority>0.8</priority></url>")

    for a in articles:
        lastmod = a["created_at"][:10] if a.get("created_at") else today
        urls.append(f"  <url><loc>{base_url}/articles/{a['slug']}</loc><lastmod>{lastmod}</lastmod><priority>0.85</priority></url>")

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
    print(f"✅ Sitemap 更新完成，共收錄 {len(urls)} 個頁面（含 {len(articles)} 篇深度文章）！")

if __name__ == "__main__":
    generate_seo_article()
