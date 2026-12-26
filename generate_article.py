import os
import json
import time
import random
from itertools import combinations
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
RECENT_ARTICLE_LOOKBACK = 15

gemini_client = genai.Client(api_key=GEMINI_API_KEY)
supabase: Client = create_client(SUPABASE_URL, SUPABASE_SERVICE_KEY)

# 2. 定義文章結構化輸出格式
class SeoArticle(BaseModel):
    title: str = Field(
        description=(
            "吸引台灣咖啡玩家點擊的 SEO 標題，包含年份 2026、核心品類關鍵字與具體差異點，"
            "控制在 32 個中文字以內，例如：'2026 家用磨豆機推薦：4 款熱門機種規格、殘粉與預算實評'"
        )
    )
    slug: str = Field(
        description="全英文小寫與連字號組成的網址代稱，必須獨特，例如: '2026-home-coffee-grinder-guide-20261226'"
    )
    excerpt: str = Field(
        description="90 到 120 字的精華導讀，開門見山點出本文比較的機型定位差異與適合族群，適合放在搜尋摘要"
    )
    content: str = Field(
        description=(
            "請撰寫 1200 到 1600 字的繁體中文專業咖啡器材選購指南（標準 Markdown 格式，使用 ## 與 ### 階層標題，不要重複輸出 H1 主標題）：\n"
            "1. 開頭結論速覽（約 120 字）：直接點出台灣玩家挑這類器材最常踩的坑，並先給一句話結論。\n"
            "2. 快速規格對比表：使用簡潔的 Markdown 表格（欄位控制在 4 欄內：機型、參考價位、核心特色、最適合誰），所有數據嚴格來自提供的資料。\n"
            "3. 選購核心指標：用白話解釋 3 個真正影響每天出杯體驗的規格（例如刀盤與殘粉、溫控穩定度、清潔與桌面空間）。\n"
            "4. 各款器材實話點評：用 ### 逐一拆解每台器材的真實優勢、明確缺點與「誰不適合買」。\n"
            "5. 依情境選購建議：條列「如果你是 XX 型玩家，直接選哪一台」與原因。\n"
            "6. 常見問題 FAQ：文末附上 3 個台灣玩家最常搜的簡短問答（以 ### Q1. ... 呈現），每題回答 2 到 3 句。"
        )
    )

def get_recent_gear_combos(limit: int = RECENT_ARTICLE_LOOKBACK) -> set[tuple]:
    res = (
        supabase.table("articles")
        .select("related_gear_ids")
        .order("created_at", desc=True)
        .limit(limit)
        .execute()
    )
    used_combos = set()
    for row in res.data or []:
        ids = row.get("related_gear_ids") or []
        if len(ids) >= 2:
            used_combos.add(tuple(sorted(str(i) for i in ids)))
    return used_combos

def pick_fresh_gears(candidates: list[dict], used_combos: set[tuple]) -> list[dict]:
    target_size = min(4, len(candidates))
    possible_combos = list(combinations(candidates, target_size))
    random.shuffle(possible_combos)

    for combo in possible_combos:
        key = tuple(sorted(str(g["id"]) for g in combo))
        if key not in used_combos:
            return list(combo)

    return list(possible_combos[0])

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

    used_combos = get_recent_gear_combos()
    selected_category = None
    gears = []

    for cat in categories:
        res = (
            supabase.table("coffee_gear")
            .select("id, name, brand, category, price_range, specs, summary, pros, cons, thumbnail_url")
            .eq("category", cat)
            .order("created_at", desc=True)
            .limit(12)
            .execute()
        )
        if res.data and len(res.data) >= 2:
            selected_category = cat
            gears = pick_fresh_gears(res.data, used_combos)
            break

    if not gears:
        print("⚠️ 資料庫中尚無足夠的同類別器材可生成對比文章，結束執行。")
        return

    gear_names = "、".join(g.get("name", "") for g in gears)
    print(f"✍️ 正在為類別【{selected_category}】生成深度選購指南：{gear_names}")

    gear_context = json.dumps(gears, ensure_ascii=False, indent=2)
    today_tag = datetime.now(timezone.utc).strftime("%Y%m%d")

    prompt = f"""
    你是一位跑過無數吧台與玩家家裡的台灣咖啡器材評測主編。請根據以下資料庫收錄的【{selected_category}】器材資料，寫一篇給台灣自煮玩家看的繁體中文選購比較指南。

    寫作與資料規範：
    1. 語氣像懂器材的老手直接給建議，多用短句與具體使用情境；禁止使用「在這個快節奏的時代」、「總而言之」、「無疑是最佳選擇」、「完美平衡」等空泛套話。
    2. 缺點要講白話、講具體（例如清潔麻煩、佔檯面、噪音或升級空間有限），讓讀者知道哪種人該跳過。
    3. 所有型號名稱、價格區間與規格只能引用下方 JSON 資料；資料裡沒寫到的數字一律寫「依官方或通路標示為準」，絕不自行編造。
    4. slug 請加上日期後綴 '-{today_tag}' 以確保網址不重複。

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
