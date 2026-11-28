import streamlit as st
import pandas as pd
import requests
from bs4 import BeautifulSoup
import re
import datetime
import time
import jpholiday
from collections import defaultdict

# 日本時間 (JST) のタイムゾーン定義
JST = datetime.timezone(datetime.timedelta(hours=9))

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


def parse_slot_text(raw_text, week_start_date):
    """テキストから「コート名」「日付」「時間帯」を抽出する"""
    text = re.sub(r'^.*?([A-Za-z0-9ア-ンあ-ん亜-熙])', r'\1', raw_text)
    pattern = r'^(.*?)\s+(\d{1,2})月(\d{1,2})日.*?[）\)]\s*(\d{1,2}):(\d{2})-(\d{1,2}):(\d{2})$'
    match = re.search(pattern, text)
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


def fetch_facility_data_for_weeks(session, shop_code, weeks, progress_bar=None, status_text=None, current_step=0, total_steps=1):
    """指定した施設のデータを取得しつつ進捗を画面に表示する"""
    today = datetime.datetime.now(JST).date()
    raw_slots = []
    consecutive_errors = 0

    for i in range(weeks):
        target_date = today + datetime.timedelta(days=i * 7)
        if i == 0:
            # 1週目は常に「今日から1週間分」を返す公式URLを使用する
            url = f"https://yoyaku.labola.jp/r/shop/{shop_code}/calendar_week/"
        else:
            url = f"https://yoyaku.labola.jp/r/shop/{shop_code}/calendar_week/{target_date.year}/{target_date.month}/{target_date.day}/"

        if consecutive_errors >= 3:
            if status_text is not None:
                st.warning(f"⚠️ {FACILITIES[shop_code]} はアクセス制限または通信エラーが続いたため検索を中断しました。")
            break

        if status_text is not None:
            status_text.text(f"🔍 {FACILITIES[shop_code]} を検索中... ({i+1}/{weeks}週目)")

        soup = None
        max_retries = 3
        for attempt in range(max_retries):
            try:
                resp = session.get(url, timeout=15)
                if resp.status_code == 404:
                    # 公開範囲外の週（404）はエラーやブロックではなくスキップする
                    consecutive_errors = 0
                    break
                if resp.status_code in (403, 429, 500, 502, 503, 504):
                    if status_text is not None:
                        status_text.text(f"⏳ サーバー応答待ちのため再試行しています... ({attempt+1}/{max_retries})")
                    time.sleep(3)
                    continue
                resp.raise_for_status()
                resp.encoding = 'utf-8'
                soup = BeautifulSoup(resp.text, 'html.parser')
                consecutive_errors = 0
                break
            except requests.RequestException:
                if status_text is not None:
                    status_text.text(f"⏳ サーバー応答待ちのため再試行しています... ({attempt+1}/{max_retries})")
                time.sleep(3)
                continue
        else:
            # 3回連続でアクセス制限・通信エラーとなった場合
            consecutive_errors += 1

        if progress_bar is not None:
            progress_bar.progress(min((current_step + i + 1) / total_steps, 1.0))

        if soup is not None:
            slots = soup.find_all('td', class_='empty')
            for slot in slots:
                raw_text = slot.text.strip()
                raw_text = re.sub(r'\s+', ' ', raw_text)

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
                        raw_slots.append(parsed)

        # サーバー負荷軽減のための短い待機
        time.sleep(0.4)

    return raw_slots


def fetch_all_data(shop_codes, show_ui=True):
    """全対象施設の空き状況を取得して2時間以上連続の枠を抽出する"""
    today = datetime.datetime.now(JST).date()
    all_raw_slots = []
    weeks = 10
    total_steps = len(shop_codes) * weeks

    progress_bar = st.progress(0) if show_ui else None
    status_text = st.empty() if show_ui else None

    session = requests.Session()
    session.headers.update({
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
        "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
    })

    current_step = 0
    try:
        for code in shop_codes:
            res = fetch_facility_data_for_weeks(session, code, weeks, progress_bar, status_text, current_step, total_steps)
            all_raw_slots.extend(res)
            current_step += weeks
    finally:
        session.close()
        if progress_bar is not None:
            progress_bar.empty()
        if status_text is not None:
            status_text.empty()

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
        with st.spinner("募集が開始されている全期間（向こう約10週間分）のデータを取得・分析しています...（約15〜25秒ほどかかります）"):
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
