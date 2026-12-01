"""
안심길 — 고령운전자 위험회피 안전경로 추천 웹 (7조 아이쿵야)
실행:  python -m streamlit run app.py
화면:  위쪽 탭 [경로 추천] [위험지도] [연구 결과]
데이터: data/ 폴더, 연구 결과 표: analysis/results/ (파일만 바꿔 끼우면 됨)
개인정보: 입력한 장소·클릭 좌표는 저장하지 않음 (화면 상태에만 잠시 보관)

화면 HTML은 한 줄 문자열로 만듦: st.markdown은 빈 줄·들여쓰기가 있으면 HTML을 글자로 보여 줄 수 있음
"""
import html
import math
import os
import time

import folium
import pandas as pd
import streamlit as st
from streamlit_folium import st_folium
from streamlit_searchbox import st_searchbox

from engine import load_engine, MAX_SNAP_M
import datetime as dt
import live_api

# ---------- 설정 (이름·숫자는 여기서만 바꾸면 됨) ----------
SERVICE_NAME = '안심길'
SERVICE_SUB = '고령운전자 위험회피 안전경로 추천 시스템'
TEAM = '7조 아이쿵야'
APP_VERSION = 'v0.2.0-draft'                # 정식 버전이 되면 v1.0.0

GPKG = 'data/links_service.gpkg'
FACILITIES = 'data/facility_nodes.csv'
LINK_MAP_CSV = 'data/seoul_link_map.csv'       # 표준링크 → 서울시 서비스링크 (실시간 속도용)
TURNS = 'data/turn_restrictions.csv'      # ITS TURNINFO 회전제한 (없으면 미반영)
RESULTS = 'analysis/results'
CENTER = (37.5795, 127.0560)              # 동대문구 중심
MAP_TILE_OPACITY = 0.7                    # 배경 지도 진하기 (0~1)

# 경로 종류: λ = 위험을 거리의 몇 배 무게로 볼지 (0.75 = 검증으로 고른 값)
MODES = {                                  # 추천(균형 잡힌 길)을 맨 앞에
    'balance': {'label': ':material/verified_user: 균형 잡힌 길 (추천)', 'lam': 0.75,
                'desc': '이동거리와 위험도를 함께 고려'},
    'near':    {'label': ':material/route: 가까운 길', 'lam': 0.0,
                'desc': '이동거리를 가장 먼저 고려'},
    'avoid':   {'label': ':material/shield: 위험을 더 피하는 길', 'lam': 1.5,
                'desc': '조금 더 돌아가도 위험을 더 피함'},
}
BASE_W, BASE_H = 1600, 900               # 기준 화면 크기. 어느 화면에서든 이 크기를 꽉 차게 확대·축소해서 똑같이 보이게 함
PANEL_H = 748                             # 왼쪽·오른쪽 패널 높이(px, 기준 화면 기준)
MAP_H = 694                               # 지도 높이(px). 아래 범례 줄과 합쳐 패널 높이와 맞춤
AUTOPLAY_SEC = 3                          # 안내 중 다음 단계로 넘어가는 간격(초)
NO_RESULT = '찾는 곳이 없어요 · 동대문구 안의 장소만 안내할 수 있어요'
FINISH_SEC = 5                            # 도착 안내 후 처음 화면으로 돌아가기까지(초)
NOW_COLOR = '#F59E0B'                     # 지금 안내 중인 구간 색
DEFAULT_MODE = 'balance'                  # 처음 화면에서 선택돼 있는 경로 종류
# 위험등급 색 (평가 대상 LINK 위험점수 5분위)
GRADES = {1: ('매우 낮음', '#7CC243'), 2: ('낮음', '#B9D63A'), 3: ('보통', '#F2CE2E'),
          4: ('높음', '#EE8A3C'), 5: ('매우 높음', '#D8403A')}
GRADE_COLOR = {g: c for g, (_, c) in GRADES.items()}
OUT_COLOR = '#A3A3AD'                     # 평가 범위 외 (동대문구 밖 경계 도로)
BLUE, PLAIN_COLOR, GREEN, AMBER = '#1F5FBF', '#5F636B', '#1E7B45', '#B7791F'
# 생활시설: (data 종류 값, 화면 이름, 아이콘)
FAC_TYPES = [('병원', '병원·의료기관', ':material/local_hospital:'),
             ('전통시장', '전통시장', ':material/storefront:'),
             ('노인돌봄시설', '노인돌봄시설', ':material/elderly:')]
FAC_SHORT = {'병원': '병원', '전통시장': '시장', '노인돌봄시설': '돌봄'}   # 버튼에 보이는 짧은 이름
# 위험모델 2025년 분리 검증 (2023~24 학습) — 설계안 V-3
MODEL_EVAL = {'auc': 0.749, 'ap': 0.299, 'base': 0.106, 'pos': 232}
ODDS_LABEL = {
    'lanes_c_4': '4차로 이상', 'lanes_c_3': '3차로', 'lanes_c_2': '2차로',
    'log_len': '도로 구간 길이', 'nat_road': '국도', 'shop_log': '주변 상가 수',
    'sig_int': '신호교차로', 'log_btw': '매개중심성 (많은 경로가 지남)', 'turn_p': '회전제한 있음',
    'spd_c_50': '제한속도 50km/h', 'spd_c_40': '제한속도 40km/h', 'spd_c_60이상': '제한속도 60km/h 이상',
    'int_type4_3지': '3지 교차로', 'int_type4_4지이상': '4지 이상 교차로', 'int_type4_비교차로': '교차로 아닌 구간',
}

st.set_page_config(page_title=f'{SERVICE_NAME} · 고령운전자 안전경로', page_icon='🛡️', layout='wide')

# ---------- 아이콘 (선 아이콘, 24×24) ----------
I_SHIELD = ('<path d="M20 13c0 5-3.5 7.5-7.66 8.95a1 1 0 0 1-.67-.01C7.5 20.5 4 18 4 13V6a1 1 0 0 1 1-1'
            'c2 0 4.5-1.2 6.24-2.72a1.17 1.17 0 0 1 1.52 0C14.51 3.81 17 5 19 5a1 1 0 0 1 1 1z"/>')
I_SHIELD_CHECK = I_SHIELD + '<path d="m9 12 2 2 4-4"/>'
I_ALERT = ('<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/>'
           '<path d="M12 9v4"/><path d="M12 17h.01"/>')
I_CLOCK = '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>'
I_PIN = '<path d="M20 10c0 5-5.5 10.2-7.4 11.8a1 1 0 0 1-1.2 0C9.5 20.2 4 15 4 10a8 8 0 0 1 16 0"/><circle cx="12" cy="10" r="3"/>'


def icon(path, size=24, color='currentColor', sw=2):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" width="{size}" height="{size}" viewBox="0 0 24 24" '
            f'fill="none" stroke="{color}" stroke-width="{sw}" stroke-linecap="round" stroke-linejoin="round" '
            f'style="flex:none">{path}</svg>')


esc = html.escape

# ---------- 화면 스타일 (큰 글씨, 카드형) ----------
st.markdown("""<style>
@import url('https://cdn.jsdelivr.net/gh/orioncactus/pretendard@v1.3.9/dist/web/variable/pretendardvariable-dynamic-subset.min.css');
html { font-size: 20px; }
.stApp, .stApp p, .stApp li, .stApp label, .stApp input, .stApp button, .stApp h1, .stApp h2, .stApp h3,
.stApp h4, .stApp td, .stApp th, .stApp div[data-baseweb], div[data-baseweb="popover"] li {
  font-family: 'Pretendard Variable', Pretendard, -apple-system, 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif; }
[data-testid="stIconMaterial"] { font-family: 'Material Symbols Rounded' !important; }
.block-container, [data-testid="stMainBlockContainer"] { max-width: 1280px; padding-top: 4.2rem !important; padding-bottom: 3rem; }
header[data-testid="stHeader"] { background: rgba(255,255,255,.85); }
p, li, label { line-height: 1.6; }
[data-testid="stVerticalBlockBorderWrapper"] { border-radius: 16px; }
div[data-baseweb="select"] > div { min-height: 2.9rem; font-size: 1.05rem; }
div[data-baseweb="popover"] li { font-size: 1.05rem; }
.stButton button { width: 100%; min-height: 2.9rem; border-radius: 12px; }
.stButton button p { font-size: 1.02rem; font-weight: 600; }
[data-testid="stCaptionContainer"] p { font-size: 0.85rem; color: #5B6270; font-weight: 400; }
/* 머리말 */
.hdr { display:flex; justify-content:space-between; align-items:center; padding:.2rem 0 .9rem; border-bottom:1px solid #E4E6EA; margin-bottom:.8rem; }
.brand { display:flex; gap:.7rem; align-items:center; }
.b-name { font-size:1.55rem; font-weight:800; letter-spacing:-.02em; line-height:1.2; }
.b-sub { font-size:.85rem; color:#5B6270; }
.b-team { font-size:.85rem; color:#5B6270; text-align:right; line-height:1.7; }
.badge { display:block; font-size:.72rem; background:#FFF4E0; color:#8A5A00; border-radius:999px; padding:.05rem .6rem; }
/* 탭 (알약 모양 라디오) */
.st-key-page div[role="radiogroup"] { display:inline-flex; gap:.3rem; background:#F0F2F5; padding:.3rem; border-radius:999px; }
.st-key-page div[role="radiogroup"] label { margin:0; padding:.42rem 1.25rem; border-radius:999px; cursor:pointer; }
.st-key-page label[data-baseweb="radio"] > div:first-child { display:none; }
.st-key-page div[role="radiogroup"] label:has(input:checked) { background:#fff; box-shadow:0 1px 3px rgba(0,0,0,.14); }
.st-key-page div[role="radiogroup"] label:has(input:checked) p { font-weight:700; color:#111; }
.st-key-page label p { font-size:1rem; color:#5B6270; }
/* 경로 종류 카드 */
.st-key-mode div[role="radiogroup"] { display:grid; grid-template-columns:repeat(3, 1fr); gap:.7rem; width:100%; }
.st-key-mode div[role="radiogroup"] label { margin:0; padding:.75rem 1rem; border:1.5px solid #E4E6EA; border-radius:14px; background:#fff; align-items:flex-start; cursor:pointer; }
.st-key-mode div[role="radiogroup"] label:has(input:checked) { border:2px solid #1F5FBF; background:#F3F7FE; }
.st-key-mode label p { font-size:1.08rem; font-weight:700; }
.st-key-mode [data-testid="stCaptionContainer"] p { font-size:.9rem; font-weight:400; }
@media (max-width: 900px) { .st-key-mode div[role="radiogroup"] { grid-template-columns:1fr; } }
/* 카드·표 */
.sec { font-size:1.12rem; font-weight:700; margin:.6rem 0 .45rem; }
.card { background:#fff; border:1px solid #E4E6EA; border-radius:16px; padding:1rem 1.15rem; margin-bottom:.8rem; }
.c-title { font-size:1.05rem; font-weight:700; margin-bottom:.6rem; }
.muted { color:#5B6270; font-size:.9rem; }
.headline { font-size:1.12rem; line-height:1.5; margin-bottom:.7rem; }
.headline b { color:#1F5FBF; }
.kpis { display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:.6rem; margin-bottom:.7rem; }
.kpi { background:#F7F8FA; border-radius:12px; padding:.7rem .85rem; }
.k-lab { font-size:.85rem; color:#5B6270; }
.k-val { font-size:1.75rem; font-weight:800; letter-spacing:-.02em; line-height:1.3; }
.k-val.good { color:#1E7B45; } .k-val.blue { color:#1F5FBF; }
.k-sub { font-size:.8rem; color:#5B6270; }
table.cmp { width:100%; border-collapse:collapse; font-size:.98rem; }
table.cmp th { font-size:.85rem; color:#5B6270; font-weight:600; }
table.cmp th, table.cmp td { padding:.45rem .3rem; border-bottom:1px solid #EDEEF1; text-align:right; }
table.cmp th:first-child, table.cmp td:first-child { text-align:left; color:#3D434C; }
table.cmp td.safe { color:#1F5FBF; font-weight:700; }
table.cmp tr.hl td { background:#FCECEF; font-weight:700; }
.reason { display:flex; gap:.7rem; align-items:flex-start; }
.re-head { font-weight:700; font-size:1.05rem; }
.sep { border-top:1px solid #EDEEF1; margin:.7rem 0 .4rem; }
.rrow { display:flex; align-items:center; gap:.55rem; padding:.32rem 0; }
.dot { width:.7rem; height:.7rem; border-radius:50%; flex:none; }
.r-name { font-weight:600; flex:1; }
.r-meta { color:#5B6270; font-size:.9rem; }
.notice { display:flex; gap:.6rem; align-items:flex-start; border:1px solid #F1D9A6; background:#FFFBF2; border-radius:12px; padding:.7rem .9rem; font-size:.88rem; color:#4A4F57; margin-bottom:.8rem; }
.hint { background:#F3F7FE; border-radius:10px; padding:.6rem .8rem; font-size:.95rem; margin-top:.3rem; }
.legend { display:flex; flex-wrap:wrap; gap:.4rem 1.3rem; font-size:.9rem; color:#3D434C; margin:.35rem 0 .2rem; }
.legend i { display:inline-block; width:1.9rem; height:.38rem; border-radius:3px; vertical-align:middle; margin-right:.4rem; }
.steps { display:grid; gap:.5rem; } .step { display:flex; gap:.6rem; align-items:baseline; }
.num { background:#1F5FBF; color:#fff; border-radius:50%; width:1.4rem; height:1.4rem; font-size:.8rem; display:inline-flex; align-items:center; justify-content:center; flex:none; }
/* 위험등급 범례 */
.lg-row { display:flex; align-items:center; gap:.8rem; padding:.42rem 0; }
.lg-bar { width:2.6rem; height:.45rem; border-radius:4px; flex:none; }
.lg-name { font-weight:700; flex:1; } .lg-desc { font-weight:600; }
/* 연구 결과 */
.flow { display:grid; grid-template-columns:repeat(5, 1fr); gap:.5rem; }
.fstep { background:#F7F8FA; border-radius:12px; padding:.7rem .8rem; }
.fstep b { display:block; font-size:.95rem; margin-bottom:.2rem; } .fstep span { font-size:.8rem; color:#5B6270; line-height:1.45; display:block; }
@media (max-width: 900px) { .flow { grid-template-columns:1fr 1fr; } }
.orow { display:grid; grid-template-columns:11rem 1fr 3rem; gap:.6rem; align-items:center; padding:.22rem 0; font-size:.88rem; }
.o-track { position:relative; height:.8rem; background:#F3F4F6; border-radius:4px; }
.o-mid { position:absolute; left:50%; top:-.2rem; bottom:-.2rem; width:1px; background:#8A9099; }
.o-bar { position:absolute; top:0; bottom:0; border-radius:3px; }
.o-val { text-align:right; font-weight:600; }
.rule { background:#262B4A; color:#fff; border-radius:12px; padding:.75rem 1rem; font-size:.95rem; margin-top:.6rem; }
.rule b { color:#FFD166; }
ul.lim { margin:.2rem 0 0 1.1rem; padding:0; } ul.lim li { font-size:.92rem; margin:.15rem 0; }
/* 결과: 안전경로 우선 안내 (v0.3) */
.hero, .card, .routes, .hint { word-break:keep-all; }
.hero { background:#F3F7FE; border-radius:16px; padding:1rem 1.15rem; margin-bottom:.8rem; }
.h-tag { display:inline-block; font-size:.8rem; font-weight:700; color:#fff; background:#1F5FBF; border-radius:999px; padding:.12rem .7rem; }
.h-title { font-size:1.45rem; font-weight:800; letter-spacing:-.02em; line-height:1.35; margin:.45rem 0 .2rem; }
.h-big { font-size:2.3rem; font-weight:800; letter-spacing:-.03em; line-height:1.2; }
.h-big span { font-size:1.15rem; font-weight:600; color:#3D434C; margin-left:.4rem; }
.facts { display:grid; gap:.35rem; margin-top:.6rem; }
.fact { display:flex; gap:.5rem; align-items:baseline; font-size:1rem; }
.fact .ic { flex:none; width:1.3rem; text-align:center; }
.fact .q { color:#5B6270; }
.routes { display:grid; grid-template-columns:1fr 1fr; gap:.6rem; margin-bottom:.8rem; }
.rt { border:1.5px solid #E4E6EA; border-radius:14px; padding:.7rem .85rem; background:#fff; }
.rt.on { border:2px solid #1F5FBF; }
.rt-name { font-size:.85rem; font-weight:700; color:#5B6270; } .rt.on .rt-name { color:#1F5FBF; }
.rt-time { font-size:1.45rem; font-weight:800; letter-spacing:-.02em; }
.rt-meta { font-size:.85rem; color:#5B6270; }
.dir { display:grid; gap:0; }
.drow { display:flex; gap:.65rem; align-items:flex-start; padding:.5rem 0; border-bottom:1px solid #EDEEF1; }
.drow:last-child { border-bottom:none; }
.d-txt { flex:1; font-size:1rem; line-height:1.45; } .d-m { font-weight:700; white-space:nowrap; }
.d-warn { display:inline-block; font-size:.75rem; font-weight:700; color:#9B1C1C; background:#FDECEC; border-radius:6px; padding:.02rem .4rem; margin-left:.3rem; }
/* ===== 가로형 앱 화면 (차량용 가로 화면 기준) ===== */
header[data-testid="stHeader"] { display:none; }
.block-container, [data-testid="stMainBlockContainer"] { max-width:100% !important; padding:.7rem 1.4rem .4rem !important; }
.stApp { background:#F2F4F7; }
.brand { display:flex; gap:.6rem; align-items:center; }
.b-name { font-size:1.35rem; } .b-sub { font-size:.74rem; }
.st-key-page div[role="radiogroup"] label { padding:.3rem 1.1rem !important; }
.b-team { text-align:right; font-size:.8rem; } .badge { display:inline-block; margin-left:.4rem; }
.st-key-page { display:flex; justify-content:center; }
.st-key-panel_in, .st-key-panel_res { background:#fff; border-radius:20px; padding:1rem 1.1rem !important; }
.st-key-panel_in [data-testid="stVerticalBlock"], .st-key-panel_res [data-testid="stVerticalBlock"] { gap:.7rem; }
.p-title { font-size:1.55rem; font-weight:800; letter-spacing:-.02em; margin-bottom:.1rem; }
.p-sub { font-size:1rem; font-weight:700; margin:.5rem 0 -.2rem; color:#3D434C; }
.st-key-panel_in label p { font-size:.92rem; font-weight:600; color:#5B6270; }
.st-key-panel_in div[data-baseweb="select"] > div { min-height:3.1rem; font-size:1.1rem; background:#F6F7F9; border-radius:12px; }
.st-key-sel_o div[data-baseweb="select"] > div { border-left:6px solid #1F5FBF; }
.st-key-sel_d div[data-baseweb="select"] > div { border-left:6px solid #C8342F; }
.st-key-mode div[role="radiogroup"] { grid-template-columns:1fr !important; gap:.45rem; }
.st-key-mode div[role="radiogroup"] label { padding:.55rem .8rem; }
.st-key-mode label p { font-size:1.02rem; }
.st-key-mode [data-testid="stCaptionContainer"] p { font-size:.82rem; }
iframe[title="streamlit_folium.st_folium"] { border-radius:20px; }
.legend { margin:0; font-size:.85rem; }
.hero { padding:1rem 1.1rem; margin-bottom:0; }
.h-tag.gray { background:#5F636B; }
.h-title { font-size:1.35rem; }
.h-big { font-size:2.6rem; }
.h-big span { display:block; margin:0; font-size:1.05rem; }
.h-live { font-size:.8rem; color:#5B6270; margin-top:.15rem; }
.fact { align-items:center; font-size:1.02rem; } .fact svg { flex:none; }
.routes { margin-bottom:0; }
.rt-time { font-size:1.7rem; } .rt-meta { font-size:.85rem; line-height:1.45; } .rt-meta .bad { color:#B42318; font-weight:600; }
.card { margin-bottom:0; }
.g-title { font-size:1.2rem; font-weight:800; margin-bottom:.7rem; }
.guide .step { font-size:1rem; }
.now { background:#111827; color:#fff; border-radius:18px; padding:.9rem 1.1rem; }
.n-top { display:flex; justify-content:space-between; font-size:.82rem; color:#9CA3AF; font-weight:600; }
.n-main { display:flex; gap:.9rem; align-items:center; margin:.4rem 0 .5rem; }
.n-arrow { flex:none; width:3.6rem; height:3.6rem; border-radius:14px; background:#F59E0B; color:#111827;
           font-size:2.2rem; font-weight:800; display:flex; align-items:center; justify-content:center; }
.n-act { font-size:1rem; color:#D1D5DB; } .n-road { font-size:1.6rem; font-weight:800; letter-spacing:-.02em; line-height:1.2; }
.n-m { font-size:1.05rem; font-weight:700; color:#FCD34D; margin-top:.1rem; }
.n-warn { display:inline-block; font-size:.75rem; color:#fff; background:#B42318; border-radius:6px; padding:.05rem .45rem; margin-left:.35rem; vertical-align:middle; }
.n-next { border-top:1px solid #374151; padding-top:.45rem; font-size:.9rem; color:#D1D5DB; }
.drow.on { background:#FFF7E6; border-radius:8px; }
.st-key-g_start button { min-height:3.4rem; }
.h-big span { letter-spacing:0; }
.st-key-mode div[role="radiogroup"] { width:100%; } .st-key-mode div[role="radiogroup"] label { width:100%; box-sizing:border-box; }
.st-key-panel_in .stButton, .st-key-panel_res .stButton { width:100%; }
.st-key-panel_in .stButton button p, .st-key-panel_res .stButton button p { font-size:.95rem; white-space:nowrap; }
.st-key-panel_in .stButton button, .st-key-panel_res .stButton button { padding:.3rem .5rem; }
.st-key-g_start button p { font-size:1.1rem !important; }
.mini { display:flex; justify-content:space-between; align-items:center; gap:.6rem; background:#F3F7FE; border-radius:14px; padding:.6rem .9rem; }
.mini b { font-size:1.3rem; white-space:nowrap; } .mini span { font-size:.85rem; color:#3D434C; line-height:1.35; white-space:nowrap; }
.st-key-mode, .st-key-mode > div { width:100% !important; }

/* 화면 확대·축소 때 iframe(지도·검색 상자) 폭이 어긋나지 않게 칸에 맞춤 */
.stElementContainer iframe { width:100% !important; }
/* 한 화면에 들어가게 간격 줄이기 */
.stElementContainer:has(> .stHtml script), .stElementContainer:has(script) { display:none !important; }
[data-testid="stMainBlockContainer"] { padding-top:.35rem !important; }
.st-key-panel_in [data-testid="stVerticalBlock"] { gap:.55rem; }
.st-key-panel_in .p-sub { margin-top:.35rem; }
.st-key-panel_in [data-testid="stRadio"] [role="radiogroup"] { gap:.3rem !important; }
.st-key-panel_in [data-testid="stRadio"] label { padding-top:.32rem !important; padding-bottom:.32rem !important; }
.st-key-panel_in .p-title { margin-bottom:0 !important; }
.st-key-b_swap button, .st-key-b_reset button { min-height:2.3rem !important; }
.st-key-panel_in [data-testid="stVerticalBlock"] { gap:.4rem !important; }
.st-key-panel_in .p-sub { margin-top:.15rem !important; }
.st-key-panel_in [data-testid="stCaptionContainer"] p { margin:0 !important; }
.st-key-panel_in [data-testid="stWidgetLabel"] { min-height:0; margin-bottom:.1rem; }
.st-key-b_swap button, .st-key-b_reset button { min-height:2.5rem; padding:.2rem .5rem; }
[class*="st-key-cat_"] button { min-height:2.2rem; padding:.1rem .3rem; }
[class*="st-key-cat_"] button p { font-size:.95rem !important; white-space:nowrap; }
.st-key-panel_in [data-testid="stExpander"] summary { padding-top:.25rem; padding-bottom:.25rem; }
.st-key-box_o, .st-key-box_d { gap:.2rem !important; }
.st-key-box_o::before, .st-key-box_d::before { font-size:.95rem; font-weight:700; color:#31343B; line-height:1.3; }
.st-key-box_o::before { content:'출발'; } .st-key-box_d::before { content:'도착'; }
.od-tag { font-weight:800; font-size:.95rem; text-align:center; border-radius:10px; padding:.55rem 0; color:#fff; }
.od-tag.o { background:#1F5FBF; } .od-tag.d { background:#C8342F; }
.st-key-panel_in [data-testid="stCaptionContainer"] p { font-size:.88rem; margin-top:-.3rem; }
.legend { flex-wrap:nowrap !important; white-space:nowrap; font-size:.85rem; gap:.9rem !important; }
/* 검색 상자 */
.st-key-box_o, .st-key-box_d { position:relative; }
/* 왼쪽 색 띠: 검색 상자(iframe) 밖에 따로 그려서, 눌렀을 때·목록 펼칠 때도 모양이 안 바뀜 */
.st-key-box_o::after, .st-key-box_d::after { content:''; position:absolute; left:1px; width:6px; height:41px;
  top:33.7px; border-radius:10px 0 0 10px; pointer-events:none; }
.st-key-box_o::after { background:#1F5FBF; } .st-key-box_d::after { background:#C8342F; }
/* 안내 버튼: 시작·일시정지를 크게, 이전/다음은 보조 */
.st-key-g_start button, .st-key-g_play button, .st-key-g_home button { min-height:3.6rem; border-radius:14px; }
.st-key-g_start button p, .st-key-g_play button p, .st-key-g_home button p { font-size:1.25rem !important; font-weight:800; }
.st-key-g_prev button, .st-key-g_next button, .st-key-g_all button { min-height:2.4rem; }
.st-key-g_prev button p, .st-key-g_next button p, .st-key-g_all button p { font-size:.85rem !important; color:#5B6270; }
/* 도착 */
.arrive { background:#1F5FBF; color:#fff; border-radius:20px; padding:1.4rem 1.2rem; text-align:center; }
.a-ic { display:flex; justify-content:center; margin-bottom:.4rem; }
.a-title { font-size:1.7rem; font-weight:800; letter-spacing:-.02em; }
.a-dest { font-size:1.15rem; font-weight:600; opacity:.95; margin-top:.2rem; }
.a-sub { font-size:.9rem; opacity:.85; margin-top:.7rem; }
.foot { text-align:center; font-size:.72rem; color:#8A9099; margin-top:.3rem; }
</style>""", unsafe_allow_html=True)


# ---------- 데이터: 처음 한 번만 읽음 ----------
@st.cache_resource(show_spinner='도로망을 불러오는 중…')
def get_engine():
    return load_engine(GPKG, FACILITIES, TURNS)


@st.cache_data
def risk_fc(_E, grades=(1, 2, 3, 4, 5), show_out=True, light=False):
    """위험지도 GeoJSON. light=True: 경로 화면 배경용 (얇게, 설명 짧게)"""
    feats = []
    L = _E.L
    has = set(L.columns)
    for r in L.itertuples():
        g = int(r.risk_grade)
        inside = r.in_ddm == 1
        if inside and g not in grades:
            continue
        if not inside and not show_out:
            continue
        p = {'name': r.ROAD_NAME, 'c': GRADE_COLOR[g] if inside else OUT_COLOR,
             'w': (3 if light else (4 if g >= 4 else 3)) if inside else 2,
             'gl': f'{g}등급 · {GRADES[g][0]}' if inside else f'평가 범위 외 (모델 추정 {g}등급)'}
        if not light:
            p['risk'] = f'{r.risk_h:.3f}'
            p['len'] = f'{r.LENGTH:,.0f} m'
            p['lanes'] = f'{int(r.LANES)}차로' if 'LANES' in has and pd.notna(r.LANES) else '-'
            p['spd'] = f'{int(r.MAX_SPD)} km/h' if 'MAX_SPD' in has and pd.notna(r.MAX_SPD) and r.MAX_SPD > 0 else '-'
            if 'acc_cnt_2324' in has and 'acc_cnt_2025' in has:
                n = (0 if pd.isna(r.acc_cnt_2324) else r.acc_cnt_2324) + (0 if pd.isna(r.acc_cnt_2025) else r.acc_cnt_2025)
                p['acc'] = f'{int(n)}건' if inside else '자료 없음'
            else:
                p['acc'] = '-'
        feats.append({'type': 'Feature', 'properties': p,
                      'geometry': {'type': 'LineString', 'coordinates': [[lo, la] for la, lo in r.latlon]}})
    return {'type': 'FeatureCollection', 'features': feats}


@st.cache_data
def read_result(name):
    path = os.path.join(RESULTS, name)
    if not os.path.exists(path):
        return None
    return pd.read_csv(path, encoding='utf-8-sig')


E = get_engine()


# ---------- 외부 API (키는 .streamlit/secrets.toml, 없으면 기존 대략값으로 동작) ----------
def secret(name):
    """secrets.toml이 있을 때만 st.secrets를 읽음 (없을 때 읽으면 화면에 빨간 안내가 뜸)"""
    paths = [os.path.join(os.getcwd(), '.streamlit', 'secrets.toml'),
             os.path.join(os.path.expanduser('~'), '.streamlit', 'secrets.toml')]
    if not any(os.path.exists(p) for p in paths):
        return os.environ.get(name, '')         # 파일이 없으면 환경변수에서 (Streamlit Cloud도 여기로 읽힘)
    try:
        return st.secrets.get(name, '') or ''
    except Exception:
        return ''


KAKAO_KEY, SEOUL_KEY = secret('KAKAO_REST_KEY'), secret('SEOUL_API_KEY')


@st.cache_resource
def get_link_map():
    return live_api.load_link_map(LINK_MAP_CSV)


@st.cache_data(ttl=300, show_spinner='실시간 교통 정보를 받는 중…')
def cached_speeds(service_links):
    return live_api.seoul_speeds(list(service_links), SEOUL_KEY)


@st.cache_data(ttl=600, show_spinner=False)
def cached_kakao(query):
    return live_api.kakao_search(query, KAKAO_KEY, size=15)


def route_minutes(*routes):
    """경로별 (분, 실시간 여부). 실시간 속도를 못 받으면 대략값"""
    lm = get_link_map()
    speeds = None
    if SEOUL_KEY and lm:
        links = tuple(sorted({x for r in routes for x in live_api.route_service_links(E, r, lm)}))
        speeds = cached_speeds(links) if links else None
    out = []
    for r in routes:
        if speeds:
            m, cover = live_api.live_minutes(E, r, speeds, lm, E.eta_speeds(r))
            out.append((m, cover))                # cover = 경로 중 실시간 속도를 받은 거리 비율
        else:
            out.append((E.eta_minutes(r), 0.0))
    return out


def live_label(cover):
    if cover >= 0.3:
        return f'실시간 교통 반영 (서울시 도로소통정보 · 경로의 {cover * 100:.0f}%)'
    if cover > 0:
        return f'실시간 교통 일부 반영 (경로의 {cover * 100:.0f}%, 나머지는 대략값)'
    return '예상 시간은 대략값 (실시간 교통 미반영)'


def arrive_at(minutes):
    t = dt.datetime.now(dt.timezone(dt.timedelta(hours=9))) + dt.timedelta(minutes=minutes)
    h = t.hour % 12 or 12
    return f'{"오전" if t.hour < 12 else "오후"} {h}:{t.minute:02d}'
ITEMS = E.search_items()
LABELS = [it['label'] for it in ITEMS]
ITEM_BY_LABEL = {it['label']: it for it in ITEMS}
FAC = E.facilities if E.facilities is not None else pd.DataFrame(columns=['이름', '종류', '세부'])


def short(label):
    return label.split('] ', 1)[-1]


# ---------- 화면 상태 ----------
ss = st.session_state
for k, v in {'o': None, 'o_label': None, 'o_name': None, 'd': None, 'd_label': None, 'd_name': None,
             'last_click': None, 'msg': None, 'fac_cat': None,
             'page': '경로 추천', 'show_risk': False,
             'lam_custom': False, 'lam_val': MODES['balance']['lam'],
             'step': 0, 'autoplay': False, 'step_t': 0.0, 'arrived_t': 0.0, 'sb_ver': 0}.items():
    ss.setdefault(k, v)


def set_place(which, node, label=None, name=None, from_box=False):
    ss[which], ss[f'{which}_label'], ss[f'{which}_name'] = node, label, name
    ss.msg = None
    if not from_box:                     # 지도·자주 가는 곳·바꾸기로 바뀌면 검색 상자 글자도 새로
        ss.sb_ver += 1


def place_search(q):
    """출발·도착 검색: 카카오 장소·주소 검색 결과만 보여 줌.
    키가 없거나 카카오가 응답하지 않을 때(또는 결과가 없을 때)만 우리 목록(생활시설·도로)으로 대신 검색"""
    q = (q or '').strip()
    if not q:
        return []
    found = cached_kakao(q) if KAKAO_KEY else None
    if found is not None:                           # 카카오가 응답함: 우리 도로망에서 갈 수 있는 곳만 보여 줌
        out = []
        for f in found:
            node, dist = E.snap(f['lat'], f['lon'])
            if dist <= MAX_SNAP_M:
                out.append((f"{f['name']} · {f['addr']}", ('k', node, f['name'])))
        if out:
            return out[:10]
    out = [(short(it['label']), ('n', it['node'], short(it['label']))) for it in E.search(q, limit=8)]
    return out or [(NO_RESULT, ('x',))]


def on_pick(which, v):
    """검색 결과를 고르면 장소를 정하고 화면 전체(지도·안내)를 다시 그림"""
    if not v:
        return
    if v[0] != 'x':                                  # 'x'는 '결과 없음' 안내 줄
        set_place(which, v[1], None, v[2])           # 검색 상자도 장소 이름만 깔끔하게 다시 표시
    else:
        ss.sb_ver += 1
    ss.need_rerun = True


def swap():
    for k in ['', '_label', '_name']:
        ss['o' + k], ss['d' + k] = ss['d' + k], ss['o' + k]
    ss.sb_ver += 1


def reset_all():
    # last_click은 지우지 않음: 지도가 마지막 클릭을 계속 돌려주므로, 지우면 옛 클릭이 다시 처리됨
    set_place('o', None)
    set_place('d', None)
    ss.fac_cat = None
    ss.step, ss.autoplay, ss.arrived_t = 0, False, 0.0
    ss.pop('mode', None)                 # 경로 종류도 기본(균형 잡힌 길)으로


def open_cat(cat):
    ss.fac_cat = None if ss.fac_cat == cat else cat
    ss.fac_pick = None


def on_fac_pick():
    lab = ss.fac_pick
    if lab:
        target = 'd' if ss.d is None else 'o'
        set_place(target, ITEM_BY_LABEL[lab]['node'], lab, short(lab))
        ss.fac_cat = None
        ss.fac_pick = None


def place_name(which):
    if ss[which] is None:
        return None
    return ss[f'{which}_name'] or '지도에서 고른 곳'


# ---------- 화면 맞춤: 기준 화면(BASE_W×BASE_H)을 창 크기에 맞춰 통째로 확대·축소 ----------
# 노트북·모니터 어디서나 같은 비율로, 스크롤 없이 꽉 차게 보이게 함
st.html(f'''<script>
(function() {{
  function fit() {{
    const s = Math.min(window.innerWidth / {BASE_W}, window.innerHeight / {BASE_H});
    document.documentElement.style.zoom = s;
  }}
  fit();
  if (!window.__ansimFit) {{ window.__ansimFit = true; window.addEventListener('resize', fit); }}
}})();
</script>''', unsafe_allow_javascript=True)


# ---------- 공통 머리말 + 탭 ----------
h1, h2, h3 = st.columns([1.25, 2, 1.1], vertical_alignment='center')
h1.markdown(f'<div class="brand">{icon(I_SHIELD_CHECK, 34, BLUE)}<div>'
            f'<div class="b-name">{esc(SERVICE_NAME)}</div><div class="b-sub">{esc(SERVICE_SUB)}</div></div></div>',
            unsafe_allow_html=True)
h2.radio('화면', ['경로 추천', '위험지도', '연구 결과'], key='page', horizontal=True, label_visibility='collapsed')
h3.markdown(f'<div class="b-team">{esc(TEAM)}<span class="badge">초안 {APP_VERSION} · 연구용</span></div>',
            unsafe_allow_html=True)


# =====================================================================
# 1. 경로 추천
# =====================================================================
def base_map(zoom=14):
    # 배경: OpenStreetMap (API 키 불필요). CARTO 회색 지도는 API 키가 있어야 해서 쓰지 않음
    # 투명도를 낮춰 경로·위험도로 색이 잘 보이게 함 (MAP_TILE_OPACITY = 1이면 원래 색)
    m = folium.Map(location=CENTER, zoom_start=zoom, tiles=None, control_scale=True)
    folium.TileLayer('OpenStreetMap', name='OpenStreetMap', opacity=MAP_TILE_OPACITY, control=False).add_to(m)
    return m


def place_marker(m, latlon, text, color):
    folium.CircleMarker(latlon, radius=11, color='white', weight=3, fill=True, fill_color=color,
                        fill_opacity=1, tooltip=text).add_to(m)
    folium.Marker(latlon, icon=folium.DivIcon(
        icon_size=(1, 1), icon_anchor=(0, 0),
        html=(f'<div style="position:absolute;transform:translate(-50%,-160%);white-space:nowrap;background:#fff;'
              f'border:1px solid #D6D9DE;border-radius:8px;padding:3px 10px;font-size:15px;font-weight:700;'
              f'color:#111;box-shadow:0 1px 4px rgba(0,0,0,.18);'
              f'font-family:Pretendard,Malgun Gothic,sans-serif">{esc(text)}</div>'))).add_to(m)


def route_map(res, near, step=None):
    """step: 지금 안내 중인 단계(dict) → 그 구간을 강조하고 지도를 그쪽으로 옮김"""
    m = base_map()
    if ss.show_risk:
        folium.GeoJson(risk_fc(E, (4, 5), False, True), name='위험도로',
                       style_function=lambda f: {'color': f['properties']['c'], 'weight': 3, 'opacity': 0.45},
                       tooltip=folium.GeoJsonTooltip(fields=['name', 'gl'], aliases=['도로', '위험등급'],
                                                     style='font-size:15px;')).add_to(m)
    if res and 'error' not in res:
        p, s = res['plain'], res['safe']
        same = p.links == s.links
        # 위험 구간 강조: 가까운 길 = 지나는 4·5등급, 그 외 = 일반경로에서 피한 4·5등급
        halo = [i for g in res['caution'] for i in g['links']] if near else res['avoided_links']
        for i in halo:
            folium.PolyLine(E.L.latlon.iat[i], color=GRADE_COLOR[int(E.L.risk_grade.iat[i])],
                            weight=16, opacity=0.38).add_to(m)
        if not near and not same:
            folium.PolyLine(p.coords, color=PLAIN_COLOR, weight=6, opacity=0.85, dash_array='10 10',
                            tooltip='일반경로 (가장 짧은 길)').add_to(m)
        folium.PolyLine(s.coords, color='white', weight=12, opacity=0.9).add_to(m)
        folium.PolyLine(s.coords, color=BLUE, weight=7, opacity=0.95,
                        tooltip='가까운 길' if near else '안전경로 (추천)').add_to(m)
        if step:                                         # 지금 안내 중인 구간
            seg = [pt for i in step['links'] for pt in E.L.latlon.iat[i]]
            folium.PolyLine(seg, color=NOW_COLOR, weight=14, opacity=0.9).add_to(m)
            folium.CircleMarker(seg[0], radius=9, color='white', weight=3, fill=True, fill_color='#111827',
                                fill_opacity=1, tooltip='지금 여기').add_to(m)
            pts = seg
            pad = (70, 70)
        else:
            pts = p.coords + s.coords
            pad = (30, 30)
        m.fit_bounds([[min(a for a, _ in pts), min(b for _, b in pts)],
                      [max(a for a, _ in pts), max(b for _, b in pts)]], padding=pad, max_zoom=17)
    for which, label, color in [('o', '출발', BLUE), ('d', '도착', '#C8342F')]:
        if ss[which] is not None:
            place_marker(m, E.node_latlon(ss[which]), f'{label} · {place_name(which)}', color)
    return m


def road_rows(groups, limit=5):
    out = ''.join(f'<div class="rrow"><span class="dot" style="background:{GRADE_COLOR[g["grade"]]}"></span>'
                  f'<span class="r-name">{esc(g["road"])}</span>'
                  f'<span class="r-meta">{g["grade"]}등급 · {g["length_m"]:,.0f} m</span></div>'
                  for g in groups[:limit])
    if len(groups) > limit:
        out += f'<div class="muted">외 {len(groups) - limit}곳</div>'
    return out


def nz(x):
    """음수·-0.0을 0으로 (화면에 -0% 가 나오지 않게)"""
    return x if x > 0 else 0.0


def mins(x):
    return f'{max(1, round(x))}분'


def dist_txt(m):
    return f'{m / 1000:.1f} km' if m >= 1000 else f'{m:,.0f} m'


def kpi(label, value, sub='', cls=''):
    return (f'<div class="kpi"><div class="k-lab">{label}</div><div class="k-val {cls}">{value}</div>'
            f'<div class="k-sub">{sub}</div></div>')


# ---------- 차례대로 안내 ----------
TURN_ARROW = {'출발': '●', '직진': '↑', '좌회전': '↰', '우회전': '↱', 'U턴': '↶',
              '왼쪽으로 살짝': '↖', '오른쪽으로 살짝': '↗'}


def now_card(steps, k, dest):
    """k: 1부터. 지금 단계를 크게, 다음 단계를 작게"""
    st_ = steps[k - 1]
    warn = '<span class="n-warn">조심 · 사고 위험 높은 도로</span>' if st_['grade'] >= 5 else ''
    nxt = (f'다음 · {esc(steps[k]["act"])} {esc(steps[k]["road"])}' if k < len(steps)
           else f'다음 · 도착 ({esc(dest)})')
    return (f'<div class="now"><div class="n-top"><span>지금 안내</span><span>{k} / {len(steps)}</span></div>'
            f'<div class="n-main"><div class="n-arrow">{TURN_ARROW.get(st_["turn"], "↑")}</div>'
            f'<div><div class="n-act">{esc(st_["act"])}</div><div class="n-road">{esc(st_["road"])}</div>'
            f'<div class="n-m">{dist_txt(st_["meters"])} 가기 {warn}</div></div></div>'
            f'<div class="n-next">{nxt}</div></div>')


def steps_list(steps, k, dest):
    rows = ''
    for i, stp in enumerate(steps, 1):
        warn = '<span class="d-warn">조심</span>' if stp['grade'] >= 5 else ''
        on = ' on' if i == k else ''
        rows += (f'<div class="drow{on}"><span class="num">{i}</span><div class="d-txt">{esc(stp["text"])} '
                 f'<span class="d-m">{dist_txt(stp["meters"])}</span>{warn}</div></div>')
    rows += (f'<div class="drow"><span class="num" style="background:#C8342F">{len(steps) + 1}</span>'
             f'<div class="d-txt"><b>도착 · {esc(dest)}</b></div></div>')
    return f'<div class="dir">{rows}</div>'


def step_go(n, total):
    """n = 0: 안내 전 / 1..total: 안내 중 / total+1: 도착"""
    ss.step = max(0, min(total + 1, n))
    ss.step_t = time.time()
    if ss.step == 0:
        ss.autoplay = False
    if ss.step == total + 1:                       # 도착
        ss.autoplay = False
        ss.arrived_t = time.time()


def start_guide(total):
    step_go(1, total)
    ss.autoplay = True                              # 실제 내비처럼 시작하면 알아서 다음 안내로


def toggle_play(total):
    ss.autoplay = not ss.autoplay
    ss.step_t = time.time()


def arrived_card(dest):
    left = max(0, FINISH_SEC - int(time.time() - ss.arrived_t))
    return (f'<div class="arrive"><div class="a-ic">{icon(I_SHIELD_CHECK, 40, "#fff")}</div>'
            f'<div class="a-title">목적지에 도착했어요</div><div class="a-dest">{esc(dest)}</div>'
            f'<div class="a-sub">안내를 마쳤어요<br>{left}초 뒤 처음 화면으로 돌아가요</div></div>')


def guide_block(steps, dest):
    """차례대로 안내: 시작 전엔 '안내 시작', 안내 중엔 지금 안내 카드 + 일시정지/계속, 끝나면 도착 카드"""
    total = len(steps)
    k = ss.step
    if k == 0:
        st.button(f'안내 시작', icon=':material/navigation:', type='primary', key='g_start',
                  on_click=start_guide, args=(total,), width='stretch')
    elif k > total:
        st.markdown(arrived_card(dest), unsafe_allow_html=True)
        st.button('처음 화면으로', icon=':material/home:', type='primary', key='g_home', on_click=reset_all,
                  width='stretch')
        return
    else:
        st.markdown(now_card(steps, k, dest), unsafe_allow_html=True)
        st.button('일시정지' if ss.autoplay else '계속 안내', key='g_play', type='primary',
                  icon=':material/pause:' if ss.autoplay else ':material/play_arrow:',
                  on_click=toggle_play, args=(total,), width='stretch')
        b1, b2, b3 = st.columns(3)
        b1.button('이전', icon=':material/chevron_left:', key='g_prev', on_click=step_go, args=(k - 1, total),
                  disabled=k <= 1, width='stretch')
        b2.button('다음', icon=':material/chevron_right:', key='g_next', on_click=step_go, args=(k + 1, total),
                  width='stretch')
        b3.button('안내 끝', icon=':material/close:', key='g_all', on_click=step_go, args=(0, total),
                  width='stretch', help='안내를 멈추고 전체 경로 보기')
    with st.expander(f'전체 안내 목록 ({total}단계)'):
        st.markdown(steps_list(steps, k, dest), unsafe_allow_html=True)


def caution_block(groups, title):
    if groups:
        body = road_rows(groups, limit=3)
    else:
        body = '<div class="muted">사고 위험이 높은 도로(4·5등급)를 지나지 않아요.</div>'
    return (f'<div class="card"><div class="c-title" style="display:flex;gap:.4rem;align-items:center">'
            f'{icon(I_ALERT, 22, AMBER)}{title}</div>{body}</div>')


def start_panel():
    st.markdown('<div class="card guide"><div class="g-title">출발지와 도착지를 정해 주세요</div><div class="steps">'
                '<div class="step"><span class="num">1</span><span>왼쪽 칸에 장소·도로 이름을 입력해 고르기</span></div>'
                '<div class="step"><span class="num">2</span><span>지도에서 출발 → 도착 순서로 누르기</span></div>'
                '<div class="step"><span class="num">3</span><span>왼쪽 <b>자주 가는 곳</b>에서 병원·시장 고르기</span></div>'
                '</div></div>', unsafe_allow_html=True)


def results_panel(res, near, steps):
    if ss.msg:
        st.warning(ss.msg)
    if res is None:
        start_panel()
        return
    if 'error' in res:
        st.warning(res['error'])
        start_panel()
        return
    p, s = res['plain'], res['safe']
    dest = place_name('d')
    if steps and ss.step > len(steps):               # 도착: 도착 안내만 크게
        guide_block(steps, dest)
        return
    if near:
        ((tp_, live_p),) = route_minutes(p)
        alt = E.compare(ss.o, ss.d, MODES['balance']['lam']) if not ss.lam_custom else None
        hint = ''
        if alt and 'error' not in alt and nz(alt['high_cut']) >= 1:
            hint = (f'<div class="hint">💡 <b>균형 잡힌 길</b>을 고르면 사고 위험이 매우 높은 구간을 '
                    f'<b>{nz(alt["high_cut"]):.0f}곳</b> 피할 수 있어요</div>')
        if ss.step:                                     # 안내 중: 지금 안내를 맨 위
            guide_block(steps, dest)
            st.markdown(f'<div class="mini"><span>가까운 길<br>도착 {arrive_at(tp_)}</span>'
                        f'<b>약 {mins(tp_)} · {dist_txt(p.dist_m)}</b></div>', unsafe_allow_html=True)
            st.markdown(caution_block(res['caution'], '이 길에서 조심할 곳'), unsafe_allow_html=True)
            return
        st.markdown(f'<div class="hero near"><span class="h-tag gray">가까운 길</span>'
                    f'<div class="h-title">가장 짧은 길로 안내해요</div>'
                    f'<div class="h-big">약 {mins(tp_)}<span>{dist_txt(p.dist_m)} · 도착 {arrive_at(tp_)}</span></div>'
                    f'<div class="h-live">{live_label(live_p)}</div>{hint}</div>', unsafe_allow_html=True)
        guide_block(steps, dest)
        st.markdown(caution_block(res['caution'], '이 길에서 조심할 곳'), unsafe_allow_html=True)
        return

    cut = nz(res['risk_cut_pct'])
    same = cut < 0.05
    (t_s, live_s), (t_p, _) = route_minutes(s, p)
    extra_m, extra_t = s.dist_m - p.dist_m, round(t_s - t_p)
    n_avoid = nz(res['high_cut'])                      # 피한 5등급(매우 위험) 구간 수
    if same:
        tag, title = '안전경로', '가장 짧은 길이 가장 안전한 길이에요'
    else:
        tag, title = '안전경로 우선', '사고 위험이 낮은 길로 안내해요'
    if same or abs(extra_m) < 50:
        f_time = '가장 짧은 길과 같은 길이에요' if same else '가장 짧은 길과 거리가 거의 같아요'
    elif extra_t >= 1:
        f_time = f'가장 짧은 길보다 <b>약 {extra_t}분</b> 더 걸려요'
    elif extra_t <= -1:
        f_time = f'가장 짧은 길보다 오히려 <b>약 {-extra_t}분</b> 빨라요'
    else:
        f_time = '가장 짧은 길과 시간은 거의 같아요'
    f_risk = (f'사고 위험이 매우 높은 구간 <b>{n_avoid:.0f}곳</b>을 피해요' if n_avoid
              else '피할 수 있는 위험 구간은 없어요')
    if ss.step:                                         # 안내 중: 지금 안내를 맨 위, 요약은 한 줄로
        guide_block(steps, dest)
        st.markdown(f'<div class="mini"><span>{tag}<br>도착 {arrive_at(t_s)}</span>'
                    f'<b>약 {mins(t_s)} · {dist_txt(s.dist_m)}</b></div>', unsafe_allow_html=True)
        st.markdown(caution_block(res['caution'], '이 길에서 조심할 곳'), unsafe_allow_html=True)
        return
    st.markdown(
        f'<div class="hero"><span class="h-tag">{tag}</span><div class="h-title">{title}</div>'
        f'<div class="h-big">약 {mins(t_s)}<span>{dist_txt(s.dist_m)} · 도착 {arrive_at(t_s)}</span></div>'
        f'<div class="h-live">{live_label(live_s)}</div>'
        f'<div class="facts"><div class="fact">{icon(I_CLOCK, 22, "#3D434C")}<span>{f_time}</span></div>'
        f'<div class="fact">{icon(I_SHIELD_CHECK, 22, GREEN)}<span>{f_risk}</span></div></div></div>'
        + ('' if same else
           f'<div class="routes"><div class="rt on"><div class="rt-name">안전한 길 · 추천</div>'
           f'<div class="rt-time">{mins(t_s)}</div>'
           f'<div class="rt-meta">{dist_txt(s.dist_m)}<br>위험 구간 {s.high}곳</div></div>'
           f'<div class="rt"><div class="rt-name">가장 짧은 길</div><div class="rt-time">{mins(t_p)}</div>'
           f'<div class="rt-meta">{dist_txt(p.dist_m)}<br><span class="bad">위험 구간 {p.high}곳</span></div></div></div>'),
        unsafe_allow_html=True)
    guide_block(steps, dest)
    st.markdown(caution_block(res['caution'], '이 길에서 조심할 곳'), unsafe_allow_html=True)
    if res['avoided']:
        with st.expander(f'피한 위험 도로 보기 ({len(res["avoided"])}곳)'):
            st.markdown('<div class="muted" style="margin-bottom:.3rem">가장 짧은 길에는 있지만 이 길에서는 빠진 4·5등급 도로</div>'
                        + road_rows(res['avoided'], limit=8), unsafe_allow_html=True)
    with st.expander('자세히 비교 (연구용 수치)'):
        st.markdown('<table class="cmp"><tr><th></th><th>일반경로</th><th>안전경로</th></tr>'
                    f'<tr><td>이동거리</td><td>{p.dist_m / 1000:.2f} km</td><td class="safe">{s.dist_m / 1000:.2f} km</td></tr>'
                    f'<tr><td>예상 시간</td><td>{t_p:.0f}분</td><td class="safe">{t_s:.0f}분</td></tr>'
                    f'<tr><td>추가 거리</td><td>-</td><td class="safe">+{nz(extra_m):,.0f} m</td></tr>'
                    f'<tr><td>누적 위험점수</td><td>{p.risk:.2f}</td><td class="safe">{s.risk:.2f}</td></tr>'
                    f'<tr><td>위험 감소</td><td>-</td><td class="safe">{cut:.0f}%</td></tr>'
                    f'<tr><td>5등급 도로 구간</td><td>{p.high}개</td><td class="safe">{s.high}개</td></tr></table>',
                    unsafe_allow_html=True)


def search_box(which, title):
    """출발·도착 검색 상자 (글자를 칠 때마다 이 상자만 다시 그림)"""
    name = place_name(which)
    st_searchbox(place_search, key=f'sb_{which}_{ss.sb_ver}', label=None,
                 placeholder='장소 이름이나 주소 (예: 경동시장)',
                 style_overrides={'searchbox': {
                     'control': {'border': '1px solid transparent', 'borderRadius': '10px', 'minHeight': '41px',
                                 'paddingLeft': '6px', 'backgroundColor': '#F3F4F7', 'fontSize': '17px'},
                     'singleValue': {'fontWeight': 600, 'fontSize': '17px'}, 'input': {'fontWeight': 600, 'fontSize': '17px'},
                     'placeholder': {'fontSize': '15px'},
                     'optionEmpty': 'hidden'},
                     'wrapper': {'padding': '1px'}},
                 default_searchterm=name or '', default_use_searchterm=False,
                 submit_function=lambda v: on_pick(which, v),
                 reset_function=lambda: set_place(which, None, from_box=True),
                 debounce=250, rerun_scope='fragment', edit_after_submit='option')
    if ss.get('need_rerun'):                        # 장소를 골랐으면 화면 전체(지도·결과)를 다시 그림
        ss.need_rerun = False
        st.rerun()


def input_panel():
    """왼쪽: 어디로 가나요 → 어떤 길로 → 자주 가는 곳 (스크롤 없이 한 화면)"""
    st.markdown('<div class="p-title">어디로 가시나요?</div>', unsafe_allow_html=True)
    for w, title in [('o', '출발'), ('d', '도착')]:
        with st.container(key=f'box_{w}'):
            st.fragment(search_box)(w, title)
    c1, c2 = st.columns(2)
    c1.button('바꾸기', icon=':material/swap_vert:', on_click=swap, key='b_swap', width='stretch')
    c2.button('처음부터', icon=':material/restart_alt:', on_click=reset_all, key='b_reset', width='stretch')

    st.markdown('<div class="p-sub">어떤 길로 가시겠어요?</div>', unsafe_allow_html=True)
    keys = list(MODES)
    mode = st.radio('경로 종류', keys, index=keys.index(DEFAULT_MODE), key='mode',
                    label_visibility='collapsed', format_func=lambda k: MODES[k]['label'],
                    disabled=ss.lam_custom)
    st.caption(MODES[mode or DEFAULT_MODE]['desc'])

    st.markdown('<div class="p-sub">자주 가는 곳</div>', unsafe_allow_html=True)
    target = '도착지' if ss.d is None else '출발지'
    cols = st.columns(len(FAC_TYPES))
    for col, (cat, label, ic) in zip(cols, FAC_TYPES):
        n = int((FAC['종류'] == cat).sum())
        col.button(FAC_SHORT.get(cat, cat), key=f'cat_{cat}', on_click=open_cat, args=(cat,),
                   type='primary' if ss.fac_cat == cat else 'secondary', help=f'{label} {n}곳', disabled=n == 0,
                   width='stretch')
    if ss.fac_cat:
        cat = ss.fac_cat
        sub = FAC[FAC['종류'] == cat].sort_values('이름')
        opts = [f'[{cat}] {r.이름}' for r in sub.itertuples() if f'[{cat}] {r.이름}' in ITEM_BY_LABEL]
        st.selectbox(f'{cat} 고르기 → {target}로 정해져요', opts, index=None, key='fac_pick',
                     on_change=on_fac_pick, placeholder='이름을 눌러 고르세요', format_func=short)
    with st.expander('연구용 설정', icon=':material/tune:'):
        st.checkbox('위험회피 강도 λ 직접 정하기', key='lam_custom')
        st.slider('위험회피 강도 λ', 0.0, 2.0, step=0.05, key='lam_val', disabled=not ss.lam_custom,
                  help='0이면 최단거리. 0.75가 검증으로 고른 값입니다.')
    return mode


def route_view(lam, near):
    """가운데 지도 + 오른쪽 결과 (안내 중에는 이 부분만 몇 초마다 다시 그림)"""
    res = E.compare(ss.o, ss.d, lam) if (ss.o is not None and ss.d is not None) else None
    ok = res is not None and 'error' not in res
    route_key = (ss.o, ss.d, lam)
    if ss.get('route_key') != route_key:                 # 경로가 바뀌면 안내는 처음으로
        ss.route_key, ss.step, ss.autoplay = route_key, 0, False
    steps = E.directions(res['plain'] if near else res['safe']) if ok else []
    if ss.autoplay and steps and time.time() - ss.get('step_t', 0) >= AUTOPLAY_SEC - 0.2:
        step_go(ss.step + 1, len(steps))                 # 안내 중: 다음 단계로 (마지막 다음은 도착)
    finishing = bool(steps) and ss.step > len(steps)
    ss.finishing = finishing
    if finishing and time.time() - ss.arrived_t >= FINISH_SEC:   # 도착 몇 초 뒤 처음 화면으로
        reset_all()
        ss.finishing = False
        st.rerun()
    if bool(ss.autoplay or finishing) != ss.get('timer_on', False):   # 타이머를 켜고 끌 때는 전체를 다시 그림
        st.rerun()
    k = ss.step if ok and 0 < ss.step <= len(steps) else 0

    c_map, c_res = st.columns([1.6, 1], gap='medium')
    with c_map:
        out = st_folium(route_map(res, near, steps[k - 1] if k else None), height=MAP_H,
                        use_container_width=True, returned_objects=['last_clicked'], key='map')
        if near:
            lg = (f'<span><i style="background:{BLUE}"></i>가까운 길</span>'
                  f'<span><i style="background:{GRADE_COLOR[5]};opacity:.5;height:.7rem"></i>조심할 구간</span>')
        else:
            lg = (f'<span><i style="background:{BLUE}"></i>안전경로</span>'
                  f'<span><i style="background:repeating-linear-gradient(90deg,{PLAIN_COLOR} 0 8px,transparent 8px 14px)">'
                  f'</i>가장 짧은 길</span>'
                  f'<span><i style="background:{GRADE_COLOR[5]};opacity:.5;height:.7rem"></i>피한 위험 구간</span>')
        if k:
            lg += f'<span><i style="background:{NOW_COLOR}"></i>지금 안내 구간</span>'
        l1, l2 = st.columns([3.4, 1.4], vertical_alignment='center')
        l1.markdown(f'<div class="legend">{lg}</div>', unsafe_allow_html=True)
        l2.toggle('주변 위험 도로', key='show_risk')
    with c_res:
        with st.container(height=PANEL_H, border=False, key='panel_res'):
            results_panel(res, near, steps)

    # 지도 클릭 처리 (같은 클릭을 두 번 처리하지 않음)
    click = (out or {}).get('last_clicked')
    if click and click != ss.last_click:
        ss.last_click = click
        node, dist = E.snap(click['lat'], click['lng'])
        if dist > MAX_SNAP_M:
            ss.msg = f'누른 곳에서 {dist:,.0f} m 안에 이용할 수 있는 도로가 없습니다. 동대문구 안의 도로 가까이를 눌러 주세요.'
        elif ss.o is None:
            set_place('o', node)
        elif ss.d is None:
            set_place('d', node)
        else:                                            # 둘 다 있으면 새로 시작
            set_place('o', node)
            set_place('d', None)
        st.rerun()


def route_page():
    c_in, c_main = st.columns([1, 3.35], gap='medium')
    with c_in:
        with st.container(height=PANEL_H, border=False, key='panel_in'):
            mode = input_panel()
    lam = float(ss.lam_val) if ss.lam_custom else MODES[mode or DEFAULT_MODE]['lam']
    near = lam == 0
    with c_main:
        ss.timer_on = bool(ss.autoplay or ss.get('finishing'))
        every = AUTOPLAY_SEC if ss.autoplay else (1 if ss.get('finishing') else None)   # 도착 후엔 1초마다 남은 시간 표시
        st.fragment(route_view, run_every=every)(lam, near)
    st.markdown(f'<div class="foot">연구용 프로토타입 · 실제 주행 안내용이 아닙니다 · '
                + ('ITS 회전제한 반영' if E.banned else '회전제한 미반영')
                + ' · 경로는 사고 위험과 거리로 찾고, 실시간 교통(서울시)은 도착 시간 계산에만 반영'
                + f' · λ = {lam:g} · 입력한 장소는 저장하지 않습니다 · {APP_VERSION}</div>',
                unsafe_allow_html=True)



# =====================================================================
# 2. 위험지도
# =====================================================================
def risk_page():
    left, right = st.columns([2, 1], gap='large')
    with right:
        rows = ''.join(f'<div class="lg-row"><span class="lg-bar" style="background:{c}"></span>'
                       f'<span class="lg-name">{g}등급</span><span class="lg-desc">{d}</span></div>'
                       for g, (d, c) in GRADES.items())
        st.markdown(f'<div class="card"><div class="c-title">도로 위험등급</div>{rows}<div class="sep"></div>'
                    f'<div class="lg-row"><span class="lg-bar" style="background:{OUT_COLOR}"></span>'
                    f'<span class="lg-name">평가 범위 외</span><span class="muted">동대문구 밖 경계 도로</span></div>'
                    f'<div class="muted" style="margin-top:.3rem">등급 = 평가 대상 도로 구간(LINK) 위험점수를 5단계로 똑같이 나눈 것.'
                    f' 평가 범위 외 도로는 사고 자료 없이 모델 추정값만 있으며 경로 탐색에만 씁니다.</div></div>',
                    unsafe_allow_html=True)
        grades = st.multiselect('지도에 표시할 등급', list(GRADES), default=list(GRADES), key='rm_grades',
                                format_func=lambda g: f'{g}등급 · {GRADES[g][0]}')
        show_out = st.checkbox('평가 범위 외 도로 함께 보기', value=True, key='rm_out')

        t = E.L[E.L['train'] == 1]
        g = t.groupby('risk_grade')
        has_acc = 'accident_2325' in t.columns
        body = ''
        for gr in sorted(GRADES, reverse=True):
            if gr not in g.groups:
                continue
            x = g.get_group(gr)
            acc = f'<td>{x["accident_2325"].mean() * 100:.1f}%</td>' if has_acc else ''
            body += (f'<tr><td><span class="dot" style="display:inline-block;margin-right:.4rem;'
                     f'background:{GRADE_COLOR[gr]}"></span>{gr}등급</td><td>{len(x):,}개</td>'
                     f'<td>{x["LENGTH"].sum() / 1000:.1f} km</td>{acc}</tr>')
        st.markdown(f'<div class="card"><div class="c-title">등급별 도로 구간</div><table class="cmp">'
                    f'<tr><th>등급</th><th>구간 수</th><th>길이</th>{"<th>사고 구간 비율</th>" if has_acc else ""}</tr>'
                    f'{body}</table><div class="muted" style="margin-top:.5rem">평가 대상 {len(t):,}개 구간 기준. '
                    f'사고 구간 비율 = 2023~2025년 고령운전자 사고가 난 구간의 비율 (서비스 모델 학습 기간과 같아 검증 지표는 아님).'
                    f'</div></div>', unsafe_allow_html=True)
    with left:
        m = base_map()
        folium.GeoJson(risk_fc(E, tuple(sorted(grades)), show_out, False), name='위험등급',
                       style_function=lambda f: {'color': f['properties']['c'], 'weight': f['properties']['w'],
                                                 'opacity': 0.85},
                       highlight_function=lambda f: {'weight': 8, 'opacity': 1},
                       tooltip=folium.GeoJsonTooltip(
                           fields=['name', 'gl', 'risk', 'lanes', 'spd', 'len', 'acc'],
                           aliases=['도로', '위험등급', '위험점수', '차로 수', '제한속도', '구간 길이', '사고 (2023~25)'],
                           style='font-size:15px;')).add_to(m)
        st_folium(m, height=700, use_container_width=True, returned_objects=[], key='riskmap')
        st.caption('도로 위에 마우스를 올리면 구간 정보가 보입니다. 위험점수는 도로 구간끼리 비교하는 상대 위험입니다.')


# =====================================================================
# 3. 연구 결과 (이미 만든 결과표를 보여 줌, 실시간 분석 없음)
# =====================================================================
def tradeoff_svg(df, pick=0.75, marks={0: (8, -6), 1: (4, 22), 16: (-14, -12)}):
    """우회율-위험감소 곡선. marks = {λ: (글자 x 이동, y 이동)} — 선택점 근처 λ는 겹쳐서 표시 안 함"""
    W, H, pl, pr, pt, pb = 660, 360, 58, 24, 18, 54
    xs, ys = df['우회율_평균'], df['위험감소_평균']
    xmax, ymax = 5 * math.ceil(xs.max() / 5), 5 * math.ceil(ys.max() / 5)

    def X(v):
        return pl + v / xmax * (W - pl - pr)

    def Y(v):
        return H - pb - v / ymax * (H - pt - pb)

    sel = df[df['lam'] == pick]
    px, py = (float(sel['우회율_평균'].iloc[0]), float(sel['위험감소_평균'].iloc[0])) if len(sel) else (None, None)
    s = [f'<svg viewBox="0 0 {W} {H}" width="100%" xmlns="http://www.w3.org/2000/svg" style="font-family:inherit">']
    if px is not None:
        s.append(f'<rect x="{X(0):.1f}" y="{pt}" width="{X(px) - X(0):.1f}" height="{H - pt - pb}" fill="#E5F4EA"/>')
        s.append(f'<text x="{X(px / 2):.1f}" y="{pt + 20}" text-anchor="middle" font-size="13" fill="#1E7B45" font-weight="700">효율 구간</text>')
    for v in range(0, ymax + 1, 5):
        s.append(f'<line x1="{pl}" x2="{W - pr}" y1="{Y(v):.1f}" y2="{Y(v):.1f}" stroke="#E4E6EA"/>'
                 f'<text x="{pl - 8}" y="{Y(v) + 4:.1f}" text-anchor="end" font-size="12" fill="#5B6270">{v}</text>')
    for v in range(0, xmax + 1, 5):
        s.append(f'<text x="{X(v):.1f}" y="{H - pb + 18}" text-anchor="middle" font-size="12" fill="#5B6270">{v}</text>')
    s.append(f'<text x="{(pl + W - pr) / 2:.1f}" y="{H - 10}" text-anchor="middle" font-size="13" fill="#3D434C">더 돌아간 거리 (%)</text>')
    s.append(f'<text transform="translate(16 {(pt + H - pb) / 2:.1f}) rotate(-90)" text-anchor="middle" font-size="13" fill="#3D434C">줄어든 누적 위험 (%)</text>')
    pts = ' '.join(f'{X(a):.1f},{Y(b):.1f}' for a, b in zip(xs, ys))
    s.append(f'<polyline points="{pts}" fill="none" stroke="#4A5BA8" stroke-width="3"/>')
    for lam, a, b in zip(df['lam'], xs, ys):
        s.append(f'<circle cx="{X(a):.1f}" cy="{Y(b):.1f}" r="4" fill="#4A5BA8"/>')
        if lam in marks:
            dx, dy = marks[lam]
            s.append(f'<text x="{X(a) + dx:.1f}" y="{Y(b) + dy:.1f}" font-size="12" fill="#5B6270" '
                     f'text-anchor="{"end" if dx < 0 else "start"}">λ={lam:g}</text>')
    if px is not None:
        s.append(f'<line x1="{X(px):.1f}" x2="{X(px):.1f}" y1="{pt}" y2="{H - pb}" stroke="#D6336C" stroke-dasharray="5 4"/>'
                 f'<circle cx="{X(px):.1f}" cy="{Y(py):.1f}" r="9" fill="#D6336C" stroke="#fff" stroke-width="3"/>'
                 f'<text x="{X(px) + 14:.1f}" y="{Y(py) + 26:.1f}" font-size="14" font-weight="700" fill="#D6336C">λ = {pick:g} (선택)</text>'
                 f'<text x="{X(px) + 14:.1f}" y="{Y(py) + 44:.1f}" font-size="12.5" fill="#3D434C">{px:.1f}% 돌아가고 위험 {py:.1f}% ↓</text>')
    s.append('</svg>')
    return ''.join(s)


def odds_bars(series):
    series = series.sort_values(ascending=False)
    m = max(abs(math.log(v)) for v in series if v > 0) or 1
    rows = []
    for k, v in series.items():
        w = abs(math.log(v)) / m * 50
        pos = f'left:50%;width:{w:.1f}%;background:#E8833A' if v >= 1 else f'left:{50 - w:.1f}%;width:{w:.1f}%;background:#4F7FC9'
        rows.append(f'<div class="orow"><div>{esc(ODDS_LABEL.get(k, k))}</div><div class="o-track"><div class="o-mid"></div>'
                    f'<div class="o-bar" style="{pos}"></div></div><div class="o-val">{v:.2f}</div></div>')
    return ''.join(rows)


def research_page():
    turn = read_result('turn_eval_summary.csv')
    lamdf = read_result('lambda_results_eval.csv')
    odds = read_result('service_odds.csv')

    # 한눈에 보기
    st.markdown('<div class="sec">연구 결과 한눈에 보기</div>', unsafe_allow_html=True)
    cards = kpi('2025년 사고 예측', f'AUC {MODEL_EVAL["auc"]:.3f}',
                f'AP {MODEL_EVAL["ap"]:.3f} (무작위 기준 {MODEL_EVAL["base"]:.3f})', 'blue')
    if turn is not None and (turn['mode'] == 'TURNINFO').any():
        r = turn[turn['mode'] == 'TURNINFO'].iloc[0]
        cards += (kpi('더 돌아간 거리', f'+{r["우회율"]:.1f}%', f'OD {int(r["n"])}쌍 평균, λ = 0.75')
                  + kpi('누적 위험 감소', f'−{r["누적위험감소"]:.1f}%', '모델 위험점수 기준', 'good')
                  + kpi('2025년 사고 도로 통과', f'−{r["사고25감소"]:.1f}%', '학습에 쓰지 않은 사고', 'good'))
    st.markdown(f'<div class="kpis">{cards}</div>', unsafe_allow_html=True)
    st.caption('위험모델은 2023~2024년 사고로 학습하고 2025년 사고로 검증. 경로 지표는 회전제한(ITS TURNINFO)을 반영한 결과.')

    # 만든 과정
    steps = [('수집·정제', 'TAAS 고령운전자 사고, ITS 표준노드링크·TURNINFO, 상가·전통시장·돌봄시설'),
             ('통합·집계', '사고를 30 m 안 가장 가까운 도로 구간에 연결, 동대문구 LINK 4,934개'),
             ('특성·학습', '차로 수·교차로·신호·상가·매개중심성 등으로 로지스틱 회귀, 도로명 단위 교차검증'),
             ('평가', '2025년 사고로 분리 검증, OD 300쌍에서 일반경로와 비교'),
             ('서비스', '2023~2025년 전체 사고로 다시 학습, 회전제한 반영 경로탐색')]
    st.markdown('<div class="sec">어떻게 만들었나요</div><div class="flow">'
                + ''.join(f'<div class="fstep"><b>{i}. {a}</b><span>{b}</span></div>' for i, (a, b) in enumerate(steps, 1))
                + '</div>', unsafe_allow_html=True)

    # λ 선정
    st.markdown('<div class="sec">우회 거리와 위험 감소의 균형점, λ = 0.75</div>', unsafe_allow_html=True)
    if lamdf is not None:
        c1, c2 = st.columns([1.25, 1], gap='large')
        with c1:
            st.markdown(f'<div class="card"><div class="c-title">돌아갈수록 위험은 얼마나 줄어들까?</div>'
                        f'{tradeoff_svg(lamdf)}</div>', unsafe_allow_html=True)
        with c2:
            show = lamdf[lamdf['lam'].isin([0, 0.5, 0.75, 1, 16])]
            body = ''
            for d in show.to_dict('records'):        # 열 이름에 %가 있어 itertuples 대신 사용
                eff = '-' if pd.isna(d.get('한계효율')) else f'{d["한계효율"]:.2f}'
                if d['lam'] == 0:
                    cells = '<td>기준</td><td>기준</td><td>기준</td>'
                else:
                    cells = (f'<td>+{d["우회율_평균"]:.1f}%</td><td>−{d["위험감소_평균"]:.1f}%</td>'
                             f'<td>−{d["사고25_경로당_감소%"]:.1f}%</td>')
                tag = {0: ' (최단)', 0.75: ' (선택)', 16: ' (최대 회피)'}.get(d['lam'], '')
                body += (f'<tr class="{"hl" if d["lam"] == 0.75 else ""}"><td>{d["lam"]:g}{tag}</td>'
                         f'{cells}<td>{eff}</td></tr>')
            st.markdown('<div class="card"><table class="cmp"><tr><th>λ</th><th>우회율</th><th>누적위험</th>'
                        f'<th>2025 사고 도로</th><th>한계효율</th></tr>{body}</table>'
                        '<div class="muted" style="margin-top:.5rem">한계효율 = 직전 단계 대비 위험 감소 증가분 ÷ 우회율 증가분. '
                        'OD 300쌍 평균, 회전제한 반영 전 실험.</div>'
                        '<div class="rule"><b>λ 선택 규칙</b> 한계효율 ≥ 1, 즉 우회율 1%p당 누적위험이 1%p 이상 '
                        '줄어드는 마지막 값 → λ = 0.75</div></div>', unsafe_allow_html=True)

    c1, c2 = st.columns(2, gap='large')
    with c1:
        if odds is not None:
            s = odds.set_index(odds.columns[0])[odds.columns[1]]
            st.markdown(f'<div class="card"><div class="c-title">어떤 도로가 더 위험할까? (보정 오즈비)</div>'
                        f'<div class="muted" style="margin-bottom:.5rem">1보다 크면 사고와 관련이 큼 · 서비스 모델(2023~2025)</div>'
                        f'{odds_bars(s)}<div class="muted" style="margin-top:.5rem">기준: 1차로, 제한속도 30 km/h 이하, '
                        f'2지 이하 교차로. 길이·상가·매개중심성은 1 표준편차당. 인과관계가 아닌 통계적 관련성입니다.</div></div>',
                        unsafe_allow_html=True)
    with c2:
        if turn is not None:
            name = {'기존': '회전제한 미반영', 'TURNINFO': '회전제한 반영 (서비스)', 'TURNINFO+U턴엄격': '회전제한 + U턴 엄격'}
            body = ''.join(f'<tr class="{"hl" if r.mode == "TURNINFO" else ""}"><td>{name.get(r.mode, r.mode)}</td>'
                           f'<td>+{r.우회율:.1f}%</td><td>−{r.누적위험감소:.1f}%</td><td>−{r.고위험감소:.1f}%</td>'
                           f'<td>−{r.사고25감소:.1f}%</td></tr>' for r in turn.itertuples(index=False))
            st.markdown('<div class="card"><div class="c-title">회전제한을 반영해도 효과가 유지될까?</div>'
                        '<table class="cmp"><tr><th></th><th>우회</th><th>누적위험</th><th>고위험</th><th>2025 사고</th></tr>'
                        f'{body}</table><div class="muted" style="margin-top:.5rem">λ = 0.75, OD 300쌍. '
                        '좌회전·직진·우회전 금지 등 ITS TURNINFO 규칙을 일반경로와 안전경로에 똑같이 적용.</div></div>',
                        unsafe_allow_html=True)
        lims = ['위험요인과 사고의 관계는 인과가 아닌 통계적 관련성입니다.',
                '사고 위치에서 30 m 밖의 사고(주로 골목·이면도로, 약 13%)는 제외했습니다.',
                '교통량 대신 매개중심성을 썼으며 실제 교통량을 대신하지는 못합니다.',
                '신호 대기·회전 지체와 실시간 교통 상황은 반영하지 않습니다.',
                '평가 OD는 무작위로 뽑아 실제 이동 수요와 다를 수 있습니다.',
                '동대문구 밖 경계 도로는 사고 자료 없이 모델 추정값만 씁니다.']
        st.markdown('<div class="card"><div class="c-title">연구의 한계</div><ul class="lim">'
                    + ''.join(f'<li>{x}</li>' for x in lims) + '</ul></div>', unsafe_allow_html=True)
    st.caption('데이터: TAAS 교통사고, 국가교통정보센터 ITS 표준노드링크·TURNINFO, 소상공인시장진흥공단 상가(상권)정보, '
               '전국전통시장표준데이터, 동대문구 장기요양기관 현황.')


# ---------- 화면 고르기 ----------
{'경로 추천': route_page, '위험지도': risk_page, '연구 결과': research_page}[ss.page]()
