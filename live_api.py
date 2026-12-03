"""
외부 API 연결 (7조 아이쿵야) — 키가 없거나 호출이 실패하면 None을 돌려줌 → 화면은 기존 대략값을 그대로 씀
  kakao_search(query, key)             카카오 로컬 키워드 검색 → [{name, addr, lat, lon}]
  seoul_speeds(service_links, key)     서울시 실시간 도로소통정보 → {서비스링크: 속도 km/h}
  live_minutes(E, route, speeds, map)  실시간 속도로 예상 시간(분) 계산 (경로 계산에는 쓰지 않음, 표시만)
키는 .streamlit/secrets.toml 에만 넣습니다 (저장소에 올리지 않음):
  KAKAO_REST_KEY = "..."
  SEOUL_API_KEY = "..."
"""
from __future__ import annotations
import json
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor

import pandas as pd

TIMEOUT = 3                                   # 초. 늦으면 포기하고 대략값 사용
DDM_RECT = '127.02,37.55,127.10,37.61'        # 카카오 검색 범위: 동대문구 일대 (경도1,위도1,경도2,위도2)
MIN_LIVE_KMH = 5                              # 실시간 속도 하한 (0 km/h 같은 이상값 방지)


def _get_json(url, headers=None):
    req = urllib.request.Request(url, headers=headers or {})
    with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
        return json.loads(r.read().decode('utf-8'))


def kakao_search(query, key, size=10):
    """장소·주소 검색. 실패하면 None"""
    if not key or not str(query).strip():
        return None
    q = urllib.parse.urlencode({'query': query, 'rect': DDM_RECT, 'size': size})
    try:
        data = _get_json(f'https://dapi.kakao.com/v2/local/search/keyword.json?{q}',
                         {'Authorization': f'KakaoAK {key}'})
    except Exception:
        return None
    return [{'name': d.get('place_name', ''),
             'addr': d.get('road_address_name') or d.get('address_name', ''),
             'lat': float(d['y']), 'lon': float(d['x'])} for d in data.get('documents', [])]


def _one_speed(link, key):
    """서울시 실시간 도로소통정보 (TrafficInfo는 XML만 지원)"""
    url = f'http://openapi.seoul.go.kr:8088/{key}/xml/TrafficInfo/1/5/{link}/'
    try:
        with urllib.request.urlopen(url, timeout=TIMEOUT) as r:
            root = ET.fromstring(r.read())
        for el in root.iter():
            if 'spd' in el.tag.lower() and el.text and el.text.strip():   # 예: prcs_spd
                return link, float(el.text)
    except Exception:
        pass
    return link, None


def seoul_speeds(service_links, key):
    """서비스링크별 실시간 속도. 키가 없거나 하나도 못 받으면 None"""
    links = sorted(set(service_links))
    if not key or not links:
        return None
    with ThreadPoolExecutor(max_workers=8) as ex:
        got = dict(ex.map(lambda s: _one_speed(s, key), links))
    got = {k: v for k, v in got.items() if v is not None and v > 0}
    return got or None


def load_link_map(path):
    """표준링크(우리 LINK_ID) → 서울시 서비스링크"""
    try:
        m = pd.read_csv(path, dtype=str, encoding='utf-8-sig')
        return dict(zip(m['LINK_ID'].astype('int64'), m['SERVICE_LINK']))
    except Exception:
        return {}


def route_service_links(E, route, link_map):
    ids = E.L.iloc[route.links]['LINK_ID']
    return [link_map[i] for i in ids if i in link_map]


def live_minutes(E, route, speeds, link_map, fallback_kmh):
    """실시간 속도가 있는 구간은 그 속도로, 없는 구간은 fallback_kmh(Series)로 계산.
    돌려주는 값: (분, 실시간 반영 비율 0~1)"""
    sub = E.L.iloc[route.links]
    total, live_m = 0.0, 0.0
    for lid, length, fb in zip(sub['LINK_ID'], sub['LENGTH'], fallback_kmh):
        spd = speeds.get(link_map.get(lid)) if speeds else None
        if spd:
            spd = max(spd, MIN_LIVE_KMH); live_m += length
        else:
            spd = fb
        total += length / 1000 / spd * 60
    return total, (live_m / sub['LENGTH'].sum() if len(sub) else 0.0)
