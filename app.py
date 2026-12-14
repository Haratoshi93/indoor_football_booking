import streamlit as st
import os
import pandas as pd
import requests
from requests.adapters import HTTPAdapter
import concurrent.futures
import re
import datetime
import time
import jpholiday
from collections import defaultdict

# 日本時間 (JST) のタイムゾーン定義
JST = datetime.timezone(datetime.timedelta(hours=9))

# コンパイル済み正規表現（HTML全体解析の代替として高速抽出に使用）
TD_EMPTY_RE = re.compile(
    r'<td\b[^>]*\bclass=["\'][^"\']*\bempty\b[^"\']*["\'][^>]*>(.*?)</td>',
    re.DOTALL,
)
TAG_RE = re.compile(r"<[^>]+>")
WS_RE = re.compile(r"\s+")
PREFIX_TRIM_RE = re.compile(r"^.*?([A-Za-z0-9ア-ンあ-ん亜-熙])")
SLOT_TEXT_RE = re.compile(
    r"^(.*?)\s+(\d{1,2})月(\d{1,2})日.*?[）\)]\s*(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$"
)

# --- 施設情報 ---
FACILITIES = {
    '3036': '森ノ宮キューズモール',
    '3453': 'セレッソフットサルパーク福島'
}

# --- ページ設定 ---
st.set_page_config(
    page_title="フットサルコート 空き状況一覧",
    layout="wide",
    initial_sidebar_state="expanded"
)

NEW_CLOUD_RUN_URL = "https://indoor-football-booking-885552808197.asia-northeast1.run.app"


def _is_legacy_streamlit_cloud() -> bool:
    """ローカル(Windows)やCloud Run以外（＝旧Streamlit Community Cloud）で起動されたか判定する。"""
    if os.environ.get("FORCE_LEGACY_REDIRECT") == "1":
        return True
    if os.environ.get("K_SERVICE"):
        return False
    if os.name == "nt":
        return False
    return True


if _is_legacy_streamlit_cloud():
    st.markdown(
        f"""
        <div style="max-width:560px;margin:40px auto;padding:28px 24px;border-radius:14px;
                    border:1px solid #e2e8f0;background:#f8fafc;text-align:center;">
            <h2 style="margin:0 0 12px;font-size:1.35rem;color:#0f172a;">
                新しい URL に引っ越しました
            </h2>
            <p style="margin:0 0 20px;font-size:0.95rem;line-height:1.6;color:#334155;">
                「フットサルコート 空き状況一覧」は Google Cloud Run へ移行しました。<br>
                ブックマークの更新をお願いいたします。
            </p>
            <p style="margin:0 0 16px;font-size:0.82rem;word-break:break-all;color:#475569;">
                {NEW_CLOUD_RUN_URL}
            </p>
        </div>
        """,
        unsafe_allow_html=True,
    )
    st.link_button(
        "新しいサイトを開く",
        NEW_CLOUD_RUN_URL,
        type="primary",
        use_container_width=True,
    )
    st.stop()

# --- カスタムCSS ---
custom_css = """
<style>
    #MainMenu, footer, header {visibility: hidden;}
    .page-header { text-align: center; padding: 20px 0; }
    .page-header h1 { font-size: 24px; font-weight: 700; margin-bottom: 8px; }
    .page-header p { font-size: 14px; color: #718096; }
    .result-panel {
        border-radius: 12px;
        padding: 16px;
        box-shadow: 0 1px 3px rgba(0,0,0,0.1);
        margin-top: 20px;
        background-color: white;
    }
</style>
"""
st.markdown(custom_css, unsafe_allow_html=True)

# --- ページヘッダー ---
st.markdown("""
<div class="page-header">
    <h1>フットサルコート<br>空き状況一覧</h1>
    <p>募集が開始されている全期間（向こう約10週間分）の「土日祝」「10:00〜20:00の間」「2時間以上連続」で空いている枠を一覧表示します</p>
</div>
""", unsafe_allow_html=True)

# --- 検索パネル ---
st.markdown("### 検索対象施設")
st.markdown("- 森ノ宮キューズモール (屋根有コートのみ)\n- セレッソフットサルパーク福島")

# 施設を固定化
selected_codes = list(FACILITIES.keys())

st.write("")  # 少し余白
search_clicked = st.button("全期間の空き状況を取得する", type="primary", use_container_width=True)


@st.cache_resource
def get_http_session():
    """SSL/TLS接続を再利用するための共有HTTPセッションを返す"""
    session = requests.Session()
    adapter = HTTPAdapter(pool_connections=10, pool_maxsize=10)
    session.mount("https://", adapter)
    session.mount("http://", adapter)
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    })
    return session


def parse_slot_text(raw_text, week_start_date):
    """テキストから「コート名」「日付」「時間帯」を抽出する"""
    text = PREFIX_TRIM_RE.sub(r"\1", raw_text)
    match = SLOT_TEXT_RE.search(text)
    if match:
        court = match.group(1)
        month = int(match.group(2))
        day = int(match.group(3))

        # 12月開始の週が翌年1月をまたぐ場合のみ年を繰り上げる（二重加算を防止）
        year = week_start_date.year + (1 if week_start_date.month == 12 and month == 1 else 0)

        try:
            date_obj = datetime.date(year, month, day)
        except ValueError:
            return None

        sh, sm = int(match.group(4)), int(match.group(5))
        eh, em = int(match.group(6)), int(match.group(7))
        return {
            'court': court,
            'date_obj': date_obj,
            'start_min': sh * 60 + sm,
            'end_min': eh * 60 + em
        }
    return None


def format_time(minutes):
    """分数を HH:MM 形式に整形する"""
    h = minutes // 60
    m = minutes % 60
    return f"{h:02d}:{m:02d}"


def fetch_single_week(session, shop_code, week_index, target_date, today):
    """指定した施設・週の空き枠データを取得して条件で絞り込む（ワーカースレッド専用）"""
    if week_index == 0:
        # 1週目は常に「今日から1週間分」を返す公式URLを使用する
        url = f"https://yoyaku.labola.jp/r/shop/{shop_code}/calendar_week/"
    else:
        url = f"https://yoyaku.labola.jp/r/shop/{shop_code}/calendar_week/{target_date.year}/{target_date.month}/{target_date.day}/"

    max_retries = 3
    for attempt in range(max_retries):
        try:
            resp = session.get(url, timeout=15)
            if resp.status_code == 404:
                # 公開範囲外の週（404）はエラーやブロックではなくスキップする
                return (shop_code, "not_found", [])
            if resp.status_code in (403, 429, 500, 502, 503, 504):
                time.sleep(1.5 * (attempt + 1))
                continue
            resp.raise_for_status()

            html = resp.content.decode("utf-8", errors="ignore")
            week_slots = []
            for cell_html in TD_EMPTY_RE.findall(html):
                raw_text = WS_RE.sub(" ", TAG_RE.sub(" ", cell_html)).strip()
                parsed = parse_slot_text(raw_text, target_date)
                if parsed:
                    # 屋根無のコート、およびパーティールームは対象外
                    if "屋根無" in parsed['court'] or "屋根なし" in parsed['court'] or "プレミアム・マルシェ・ロマン" in parsed['court']:
                        continue

                    dt = parsed['date_obj']

                    # 早朝（10時より前に開始）の枠は集まりにくいため除外
                    if parsed['start_min'] < 600:
                        continue

                    # 夜遅く（20時より後に終了）の枠も避けたいため除外
                    if parsed['end_min'] > 1200:
                        continue

                    # 土日祝・今日以降のみ
                    if dt >= today and (dt.weekday() >= 5 or jpholiday.is_holiday(dt)):
                        parsed['facility'] = FACILITIES[shop_code]
                        week_slots.append(parsed)

            return (shop_code, "ok", week_slots)
        except requests.RequestException:
            time.sleep(1.5 * (attempt + 1))
            continue

    return (shop_code, "error", [])


def fetch_all_data(shop_codes, show_ui=True):
    """全対象施設の空き状況を高効率な並列処理で取得して2時間以上連続の枠を抽出する"""
    today = datetime.datetime.now(JST).date()
    all_raw_slots = []
    weeks = 10
    total_steps = len(shop_codes) * weeks

    session = get_http_session()

    # 応答サイズが重い施設（3453）を先に投入し、並列処理末尾の待ち時間を最小化する
    ordered_codes = sorted(shop_codes, key=lambda c: 0 if c == '3453' else 1)
    tasks = []
    for code in ordered_codes:
        for i in range(weeks):
            target_date = today + datetime.timedelta(days=i * 7)
            tasks.append((code, i, target_date))

    progress_bar = st.progress(0) if show_ui else None
    status_text = st.empty() if show_ui else None
    if status_text is not None:
        status_text.text(f"⚡ 全期間を並列で高速検索中... (0/{total_steps}週 完了)")

    error_counts = defaultdict(int)
    completed = 0
    try:
        with concurrent.futures.ThreadPoolExecutor(max_workers=8) as executor:
            futures = [
                executor.submit(fetch_single_week, session, code, i, target_date, today)
                for code, i, target_date in tasks
            ]
            for future in concurrent.futures.as_completed(futures):
                shop_code, status, week_slots = future.result()
                completed += 1
                if status == "error":
                    error_counts[shop_code] += 1
                elif week_slots:
                    all_raw_slots.extend(week_slots)

                if progress_bar is not None:
                    progress_bar.progress(min(completed / total_steps, 1.0))
                if status_text is not None:
                    status_text.text(f"⚡ 全期間を並列で高速検索中... ({completed}/{total_steps}週 完了)")
    finally:
        if progress_bar is not None:
            progress_bar.empty()
        if status_text is not None:
            status_text.empty()

    if show_ui and error_counts:
        for code, err_cnt in error_counts.items():
            st.warning(f"⚠️ {FACILITIES[code]} の一部週（{err_cnt}週分）で通信エラーが発生しました。")

    # 重複排除
    unique_slots = {}
    for s in all_raw_slots:
        key = (s['facility'], s['date_obj'], s['court'], s['start_min'])
        unique_slots[key] = s
    all_raw_slots = list(unique_slots.values())

    # --- 2時間連続枠の抽出と結合 ---
    grouped = defaultdict(list)
    for s in all_raw_slots:
        grouped[(s['facility'], s['date_obj'], s['court'])].append(s)

    valid_slots = []
    for key, group in grouped.items():
        group.sort(key=lambda x: x['start_min'])

        merged = []
        current = None
        for s in group:
            if current is None:
                current = dict(s)
            else:
                if current['end_min'] == s['start_min']:
                    current['end_min'] = s['end_min']
                else:
                    merged.append(current)
                    current = dict(s)
        if current:
            merged.append(current)

        for m in merged:
            duration = m['end_min'] - m['start_min']
            if duration >= 120:
                hours = duration / 60
                wd = ["月", "火", "水", "木", "金", "土", "日"][m['date_obj'].weekday()]
                holiday_name = jpholiday.is_holiday_name(m['date_obj'])
                if holiday_name:
                    wd = f"祝({wd})"

                if m['date_obj'].year == today.year:
                    date_label = f"{m['date_obj'].month}月{m['date_obj'].day}日（{wd}）"
                else:
                    date_label = f"{m['date_obj'].year}年{m['date_obj'].month}月{m['date_obj'].day}日（{wd}）"

                valid_slots.append({
                    "施設": m['facility'],
                    "日付": date_label,
                    "_sort_date": m['date_obj'].year * 10000 + m['date_obj'].month * 100 + m['date_obj'].day,
                    "時間帯": f"{format_time(m['start_min'])}-{format_time(m['end_min'])}",
                    "連続時間": f"{hours:g}時間",
                    "コート": m['court']
                })

    return valid_slots


if search_clicked:
    if not selected_codes:
        st.warning("施設を1つ以上選択してください。")
    else:
        with st.spinner("募集が開始されている全期間（向こう約10週間分）のデータを高速取得しています...（約4〜6秒ほどかかります）"):
            try:
                data = fetch_all_data(selected_codes)
            except Exception as e:
                st.error(f"取得処理でエラーが発生しました: {e}")
                st.stop()

            if data:
                df = pd.DataFrame(data)

                # 取得できた最新の空き枠の日付を算出する
                max_sort = int(df['_sort_date'].max())
                max_year = max_sort // 10000
                max_month = (max_sort % 10000) // 100
                max_day = max_sort % 100

                df = df.sort_values(by=['_sort_date', '時間帯', '施設']).drop(columns=['_sort_date'])

                st.success(f"向こう約2ヶ月半間で、{len(data)}件の「土日祝で2時間以上連続する空き枠」が見つかりました！")
                st.info(f"💡 【システム状況】システムが一番遠くまで取得できた空き枠の日付は {max_year}年{max_month}月{max_day}日 でした。")

                st.markdown('<div class="result-panel">', unsafe_allow_html=True)
                st.dataframe(df, use_container_width=True, hide_index=True)

                st.markdown("### 予約リンク")
                for code in selected_codes:
                    st.markdown(f"- [{FACILITIES[code]}](https://yoyaku.labola.jp/r/shop/{code}/calendar_week/)")
                st.markdown('</div>', unsafe_allow_html=True)

            else:
                st.info("募集が開始されている全期間において、土日祝に2時間以上連続する空き枠は見つかりませんでした。")
