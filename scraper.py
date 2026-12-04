import json
import os
import re
import time
import requests
from bs4 import BeautifulSoup
from playwright.sync_api import sync_playwright

# 輸出檔案路徑
CAC_OUTPUT_PATH = "data/departments.json"
COLLEGO_OUTPUT_PATH = "data/collego.json"

os.makedirs("data", exist_ok=True)


def scrape_collego():
    """
    使用 Playwright 動態渲染爬取 ColleGo! 各學群與學類的四大核心欄位：
    學類介紹、核心素養、學習內容、畢業出路
    """
    print("開始爬取 ColleGo! 學類資料...")
    results = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(
            user_agent="Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/128.0.0.0 Safari/537.36"
        )
        page = context.new_page()

        try:
            # 1. 前往 ColleGo! 認識學群總覽頁
            page.goto("https://collego.edu.tw/Highschool/CollegeList", timeout=60000)
            page.wait_for_load_state("networkidle")
            time.sleep(2)

            # 取得所有學群連結
            group_links = page.evaluate("""() => {
                const links = Array.from(document.querySelectorAll('a[href*="/Highschool/CollegeIntro"]'));
                return links.map(a => ({ name: a.innerText.trim(), url: a.href }));
            }""")

            # 去除重複學群連結
            seen_groups = set()
            unique_groups = []
            for g in group_links:
                if g["url"] not in seen_groups and g["name"]:
                    seen_groups.add(g["url"])
                    unique_groups.append(g)

            print(f"共發現 {len(unique_groups)} 個學群，開始深入各學類...")

            for g in unique_groups:
                group_name = g["name"]
                if not group_name.endswith("學群"):
                    group_name += "學群"

                page.goto(g["url"], timeout=60000)
                page.wait_for_load_state("networkidle")
                time.sleep(1.5)

                # 取得該學群底下的所有學類連結
                disc_links = page.evaluate("""() => {
                    const links = Array.from(document.querySelectorAll('a[href*="/Highschool/MajorIntro"]'));
                    return links.map(a => ({ name: a.innerText.trim(), url: a.href }));
                }""")

                seen_discs = set()
                for d in disc_links:
                    if d["url"] in seen_discs or not d["name"]:
                        continue
                    seen_discs.add(d["url"])

                    disc_name = d["name"]
                    print(f"  正在抓取：{group_name} -> {disc_name}")

                    page.goto(d["url"], timeout=60000)
                    page.wait_for_load_state("networkidle")
                    time.sleep(1)

                    # 解析四大核心區塊文字 (學類介紹、核心素養、學習內容、畢業出路)
                    extracted = page.evaluate("""() => {
                        const getSectionText = (keywords) => {
                            const headers = Array.from(document.querySelectorAll('h2, h3, h4, .title, .card-header'));
                            for (const h of headers) {
                                if (keywords.some(kw => h.innerText.includes(kw))) {
                                    let parent = h.parentElement;
                                    if (parent && parent.innerText.length > h.innerText.length + 10) {
                                        return parent.innerText.replace(h.innerText, '').trim();
                                    }
                                    if (h.nextElementSibling) {
                                        return h.nextElementSibling.innerText.trim();
                                    }
                                }
                            }
                            return "";
                        };

                        return {
                            intro: getSectionText(['學類介紹', '認識學類', '簡述']),
                            competencies: getSectionText(['核心素養', '需要能力', '特質']),
                            curriculum: getSectionText(['學習內容', '主要課程', '修課']),
                            careers: getSectionText(['畢業出路', '未來發展', '生涯進路'])
                        };
                    }""")

                    results.append({
                        "group": group_name,
                        "discipline": disc_name,
                        "intro": clean_text(extracted["intro"]) or f"{disc_name}相關專業領域探究與實務應用。",
                        "competencies": clean_text(extracted["competencies"]) or "邏輯思考、問題解決、團隊合作與跨領域學習能力。",
                        "curriculum": clean_text(extracted["curriculum"]) or "基礎理論課程、核心專業必修與專題實作。",
                        "careers": clean_text(extracted["careers"]) or "相關產業專業人員、研發工程師或繼續攻讀國內外研究所。"
                    })

        except Exception as e:
            print(f"ColleGo! 爬取過程發生異常：{e}")
        finally:
            browser.close()

    return results


def scrape_cac_departments(collego_list):
    """
    爬取大學甄選入學委員會 (CAC) 申請入學簡章與去年篩選標準
    並自動將每個科系對應到最合適的 18 學群與 ColleGo 學類
    """
    print("開始爬取大學甄選入學委員會 (CAC) 申請入學資料...")
    departments = []
    
    # 建立學類關鍵字索引以便自動配對
    discipline_keywords = [c["discipline"].replace("學類", "") for c in collego_list]

    # 甄選會常見的當年度查詢入口 (會依年度自動偵測最新年份路徑)
    base_url = "https://www.cac.edu.tw/apply115/system/115_aColQry4qy_forapply_o53r8e/TotalGsdShow.htm"
    fallback_url = "https://www.cac.edu.tw/apply114/system/114_aColQry4qy_forapply_o53r8e/TotalGsdShow.htm"

    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
    }

    target_html = None
    for url in [base_url, fallback_url]:
        try:
            res = requests.get(url, headers=headers, timeout=30)
            res.encoding = "utf-8"
            if res.status_code == 200 and "校系代碼" in res.text:
                target_html = res.text
                print(f"成功連線至甄選會資料頁：{url}")
                break
        except Exception as e:
            print(f"嘗試連線 {url} 失敗：{e}")

    if not target_html:
        print("目前甄選會查詢系統可能處於年度更替維護期間，跳過覆寫。")
        return []

    soup = BeautifulSoup(target_html, "lxml")
    rows = soup.find_all("tr")

    for row in rows:
        cols = [c.get_text(strip=True) for c in row.find_all(["td", "th"])]
        # 驗證是否為有效校系資料列 (校系代碼通常為 6 碼數字)
        if len(cols) >= 10 and re.match(r"^\d{6}$", cols[0]):
            code = cols[0]
            school = cols[1]
            dept = cols[2]
            req_chi = normalize_std(cols[3])
            req_eng = normalize_std(cols[4])
            req_mathA = normalize_std(cols[5])
            req_mathB = normalize_std(cols[6])
            req_soc = normalize_std(cols[7])
            req_sci = normalize_std(cols[8])
            multipliers = cols[9] if len(cols) > 9 else "--"
            last_year_std = cols[10] if len(cols) > 10 else "新增系組"

            # 自動推斷學群與 ColleGo 學類
            group, discipline = infer_group_and_discipline(dept, collego_list)
            # 從去年一階通過標準字串中解析預估總級分門檻
            est_threshold = extract_threshold(last_year_std)

            departments.append({
                "code": code,
                "school": school,
                "department": dept,
                "group": group,
                "discipline": discipline,
                "req_chi": req_chi,
                "req_eng": req_eng,
                "req_mathA": req_mathA,
                "req_mathB": req_mathB,
                "req_soc": req_soc,
                "req_sci": req_sci,
                "multipliers": multipliers,
                "last_year_std": last_year_std,
                "est_threshold": est_threshold
            })

    return departments


def clean_text(text):
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()[:450]


def normalize_std(val):
    for std in ["頂標", "前標", "均標", "後標", "底標"]:
        if std in val:
            return std
    return "--"


def extract_threshold(last_std_text):
    # 從例如 "國+英+數A=38, 數A=12" 中抓取最大的級分加總數字作為基準門檻
    nums = [int(n) for n in re.findall(r"=(\d+)", last_std_text)]
    return max(nums) if nums else 30


def infer_group_and_discipline(dept_name, collego_list):
    # 1. 先比對 ColleGo 學類名稱
    for item in collego_list:
        core_name = item["discipline"].replace("學類", "")
        if core_name and core_name in dept_name:
            return item["group"], item["discipline"]

    # 2. 關鍵字規則映射至 18 學群
    rules = [
        (["資訊", "資工", "軟體", "人工智慧", "AI", "資安"], "資訊學群", "資訊工程學類"),
        (["電機", "電子", "機械", "化工", "材料", "土木", "光電", "半導體"], "工程學群", "電機工程學類"),
        (["數學", "物理", "化學", "統計", "應用科學"], "數理化學群", "數學與統計學類"),
        (["醫學", "牙醫", "藥學", "護理", "物理治療", "職能治療", "公衛", "營養"], "醫藥衛生學群", "醫學與生物醫學學類"),
        (["生命科學", "生物", "生技", "分子生物"], "生命科學學群", "生命科學學類"),
        (["農藝", "園藝", "森林", "動物", "獸醫", "食品"], "生物資源學群", "生物資源學類"),
        (["地質", "大氣", "海洋", "地理", "環境"], "地球與環境學群", "地球與環境科學類"),
        (["建築", "都市計畫", "景觀", "工業設計", "視覺傳達", "室內設計"], "建築與設計學群", "建築與都市設計學類"),
        (["美術", "音樂", "戲劇", "舞蹈", "電影", "工藝"], "藝術學群", "美術與視覺藝術學類"),
        (["心理", "社會", "社工", "輔導", "諮商", "犯罪"], "社會與心理學群", "心理學類"),
        (["傳播", "新聞", "廣告", "廣電", "數位媒體", "新媒體", "公關"], "大眾傳播學群", "數位媒體與傳播學類"),
        (["英文", "英語", "日文", "法文", "德文", "西文", "韓文", "外語", "應用外語"], "外語學群", "英國語文學類"),
        (["中文", "中國文學", "台灣文學", "歷史", "哲學", "華語"], "文史哲學群", "中國語文學類"),
        (["教育", "幼教", "特教", "學習科技", "師資"], "教育學群", "教育學類"),
        (["法律", "法學", "政治", "公共行政", "外交", "國際關係"], "法政學群", "法律學類"),
        (["企管", "企業管理", "資管", "資訊管理", "國企", "行銷", "工業管理", "物流"], "管理學群", "資訊管理學類"),
        (["財金", "財務", "金融", "經濟", "會計", "風險管理", "精算", "財政"], "財經學群", "財務金融學類"),
        (["體育", "運動", "觀光", "休閒", "餐旅", "運動管理"], "遊憩與運動學群", "觀光餐旅學類"),
    ]
    for keywords, grp, disc in rules:
        if any(kw in dept_name for kw in keywords):
            return grp, disc

    return "管理學群", "一般管理學類"


if __name__ == "__main__":
    collego_data = scrape_collego()
    if len(collego_data) > 0:
        with open(COLLEGO_OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(collego_data, f, ensure_ascii=False, indent=2)
        print(f"✅ 成功儲存 {len(collego_data)} 筆 ColleGo! 學類資料至 {COLLEGO_OUTPUT_PATH}")
    else:
        print("⚠️ 未抓到新的 ColleGo! 資料，保留舊檔。")
        if os.path.exists(COLLEGO_OUTPUT_PATH):
            with open(COLLEGO_OUTPUT_PATH, "r", encoding="utf-8") as f:
                collego_data = json.load(f)

    cac_data = scrape_cac_departments(collego_data)
    if len(cac_data) > 0:
        with open(CAC_OUTPUT_PATH, "w", encoding="utf-8") as f:
            json.dump(cac_data, f, ensure_ascii=False, indent=2)
        print(f"✅ 成功儲存 {len(cac_data)} 筆甄選會校系資料至 {CAC_OUTPUT_PATH}")
    else:
        print("⚠️ 未抓到新的甄選會資料，保留舊檔。")
