#!/usr/bin/env python3
"""
soccerverse_division_analyser_9401.py

Script ampliado para Soccerverse:
1. Obtiene información del club objetivo.
2. Detecta su liga/división.
3. Obtiene los equipos de la misma división usando la clasificación disponible.
4. Consulta información básica y plantilla de cada rival.
5. Calcula métricas comparables.
6. Evalúa las posibilidades de ascenso del club objetivo frente a los demás equipos.
7. Genera JSON y CSV listos para análisis.

Uso básico:
    python soccerverse_division_analyser_9401.py --club-id 9401

Uso recomendado:
    python soccerverse_division_analyser_9401.py --club-id 9401 --output-dir analisis_division_9401

Uso con formaciones válidas:
    python soccerverse_division_analyser_9401.py --club-id 9401 --valid-formations "4-4-2,4-3-3,4-2-3-1"

Notas:
- No inventa formaciones. Solo usa las que le pases por --valid-formations o las detectadas en el JSON.
- Evalúa el ascenso de forma orientativa, usando datos disponibles: clasificación, calidad de plantilla,
  profundidad, disponibilidad y métricas relativas frente a rivales de división.
- Mantiene pausas entre llamadas para evitar un uso agresivo de la API.
"""

from __future__ import annotations

import argparse
import csv
import datetime as dt
import json
import os
import re
import time
from collections import defaultdict
from pathlib import Path
from statistics import mean
from typing import Any, Dict, Iterable, List, Optional, Tuple

import requests

REST_BASE = "https://services.soccerverse.com/api"
GSP_URL = "https://services.soccerverse.com/gsp/"
MONETARY_DIVISOR = 10000

VALID_PLAY_STYLES = ["Normal", "Defensivo", "Ofensivo", "Pases", "Contraataque", "Balón Largo"]

POSITION_NUMBER_MAP = {
    0: "GK", 1: "GK",
    2: "DF", 3: "DF", 4: "DF",
    5: "MF", 6: "MF", 7: "MF", 8: "MF",
    9: "FW", 10: "FW", 11: "FW",
}

POSITION_FAMILY_KEYWORDS = {
    "GK": ["GK", "PORT", "GOAL", "KEEPER", "POR"],
    "DF": ["DF", "DEF", "CB", "DC", "LB", "RB", "LWB", "RWB", "BACK", "CENTRAL"],
    "MF": ["MF", "MID", "MC", "CM", "DM", "CDM", "AM", "CAM", "MCO", "MED"],
    "FW": ["FW", "ST", "CF", "DEL", "FWD", "LW", "RW", "EXT", "ATT"],
}

TARGET_DEPTH = {"GK": 2, "DF": 7, "MF": 7, "FW": 4}


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def to_float(value: Any) -> Optional[float]:
    if value in (None, "", [], {}):
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        try:
            return float(value.replace("%", "").replace(",", ".").strip())
        except ValueError:
            return None
    return None


def to_bool(value: Any) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    if isinstance(value, str):
        return value.strip().lower() in {"1", "true", "yes", "y", "si", "sí"}
    return False


def first_non_empty(*values: Any) -> Any:
    for value in values:
        if value not in (None, "", [], {}):
            return value
    return None


def normalize_position(raw: Any) -> Tuple[str, str]:
    if raw is None:
        return "unknown", "unknown"
    if isinstance(raw, int):
        return str(raw), POSITION_NUMBER_MAP.get(raw, "unknown")
    if isinstance(raw, list):
        raw_text = "/".join(str(x) for x in raw)
    else:
        raw_text = str(raw)
    text = raw_text.upper().strip()
    if text.isdigit():
        n = int(text)
        return raw_text, POSITION_NUMBER_MAP.get(n, "unknown")
    for family, keywords in POSITION_FAMILY_KEYWORDS.items():
        if any(keyword in text for keyword in keywords):
            return raw_text, family
    return raw_text, "unknown"


def get_items(payload: Any) -> List[Any]:
    if isinstance(payload, list):
        return payload
    if isinstance(payload, dict):
        if isinstance(payload.get("items"), list):
            return payload["items"]
        if isinstance(payload.get("data"), list):
            return payload["data"]
        if isinstance(payload.get("data"), dict):
            return [payload["data"]]
    return []


class SoccerverseClient:
    def __init__(self, pause: float = 0.15, max_pages: int = 20):
        self.pause = pause
        self.max_pages = max_pages
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "soccerverse-division-analyser/1.0"})
        cf_secret = os.getenv("CLOUDFLARE_BYPASS_SECRET")
        if cf_secret:
            self.session.headers.update({"x-cf-bypass-secret": cf_secret})

    def _sleep(self):
        if self.pause:
            time.sleep(self.pause)

    def rest_get(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 30) -> Any:
        self._sleep()
        url = f"{REST_BASE}{path if path.startswith('/') else '/' + path}"
        response = self.session.get(url, params=params or {}, timeout=timeout)
        if response.status_code == 404:
            return {"_not_found": True, "url": response.url, "status_code": 404}
        response.raise_for_status()
        if "application/json" in response.headers.get("content-type", ""):
            return response.json()
        return {"_raw_text": response.text, "url": response.url}

    def rest_all_pages(self, path: str, params: Optional[Dict[str, Any]] = None, per_page: int = 100) -> Dict[str, Any]:
        params = dict(params or {})
        params.setdefault("per_page", per_page)
        all_items: List[Any] = []
        first: Optional[Dict[str, Any]] = None
        for page in range(1, self.max_pages + 1):
            params["page"] = page
            payload = self.rest_get(path, params)
            if not isinstance(payload, dict):
                return {"items": payload, "_note": "Respuesta no paginada"}
            if first is None:
                first = dict(payload)
            items = payload.get("items")
            if not isinstance(items, list):
                return payload
            all_items.extend(items)
            total_pages = payload.get("total_pages")
            if not total_pages or page >= int(total_pages):
                break
        result = first or {}
        result["items"] = all_items
        result["_pages_fetched"] = page
        return result

    def gsp(self, method: str, params: Optional[Dict[str, Any]] = None, request_id: int = 1, timeout: int = 30) -> Dict[str, Any]:
        self._sleep()
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method, "params": params or {}}
        response = self.session.post(GSP_URL, json=payload, timeout=timeout)
        response.raise_for_status()
        body = response.json()
        if "error" in body:
            return {"_error": body["error"], "method": method, "params": params or {}}
        result = body.get("result", {})
        return {
            "method": method,
            "params": params or {},
            "state": result.get("state"),
            "height": result.get("height"),
            "blockhash": result.get("blockhash"),
            "chain": result.get("chain"),
            "gameid": result.get("gameid"),
            "data": result.get("data"),
        }


def safe_call(label: str, func, *args, **kwargs) -> Tuple[str, Any]:
    try:
        return label, func(*args, **kwargs)
    except Exception as exc:
        return label, {"_error": str(exc), "_type": exc.__class__.__name__}


def active_season_id(seasons: Any) -> Optional[int]:
    data = seasons.get("data") if isinstance(seasons, dict) else None
    if not isinstance(data, list):
        return None
    open_seasons = [s for s in data if isinstance(s, dict) and s.get("finished") is False and s.get("season_id") is not None]
    if open_seasons:
        return int(sorted(open_seasons, key=lambda x: x.get("season_id", 0), reverse=True)[0]["season_id"])
    valid = [s for s in data if isinstance(s, dict) and s.get("season_id") is not None]
    if valid:
        return int(sorted(valid, key=lambda x: x.get("season_id", 0), reverse=True)[0]["season_id"])
    return None


def detect_league_id(club_details: Any, clubs_league: Any, league_table: Any = None) -> Optional[int]:
    ids: List[int] = []

    def walk(value: Any):
        if isinstance(value, dict):
            for k, v in value.items():
                if k == "league_id" and isinstance(v, int):
                    ids.append(v)
                else:
                    walk(v)
        elif isinstance(value, list):
            for x in value:
                walk(x)

    walk(clubs_league)
    walk(club_details)
    walk(league_table)
    return ids[0] if ids else None


def detect_competition_context(club_id: int, league_table_payload: Any, club_details: Any) -> Dict[str, Any]:
    rows = get_items(league_table_payload)
    own_row = None
    for row in rows:
        if isinstance(row, dict) and row.get("club_id") == club_id:
            own_row = row
            break
    ctx = {
        "league_id": None,
        "country_id": None,
        "division": None,
        "season_id": None,
        "own_table_row": own_row,
    }
    for source in [own_row, *(get_items(club_details)[:1])]:
        if not isinstance(source, dict):
            continue
        for key in ["league_id", "country_id", "division", "season_id"]:
            if ctx.get(key) is None and source.get(key) is not None:
                ctx[key] = source.get(key)
    return ctx


def player_name(row: Dict[str, Any]) -> str:
    return str(first_non_empty(row.get("name"), row.get("player_name"), row.get("full_name"), row.get("player_id"), "Sin nombre"))


def normalize_player(row: Dict[str, Any]) -> Dict[str, Any]:
    raw_pos = first_non_empty(row.get("positions"), row.get("position"), row.get("position_id"))
    raw_position, family = normalize_position(raw_pos)
    return {
        "player_id": row.get("player_id"),
        "name": player_name(row),
        "age": to_float(row.get("age")),
        "raw_position": raw_position,
        "family": family,
        "rating": to_float(first_non_empty(row.get("rating"), row.get("overall"))),
        "rating_gk": to_float(row.get("rating_gk")),
        "rating_tackling": to_float(row.get("rating_tackling")),
        "rating_passing": to_float(row.get("rating_passing")),
        "rating_shooting": to_float(row.get("rating_shooting")),
        "rating_stamina": to_float(row.get("rating_stamina")),
        "fitness": to_float(row.get("fitness")),
        "morale": to_float(row.get("morale")),
        "injured": to_bool(row.get("injured")),
        "banned": to_bool(row.get("banned")),
        "value": to_float(first_non_empty(row.get("value_svc"), row.get("value"))),
        "wages": to_float(first_non_empty(row.get("wages_svc"), row.get("wages"), row.get("wage_svc"), row.get("wage"))),
    }


def merge_squad(rest_players: Any, gsp_squad: Any) -> List[Dict[str, Any]]:
    merged: Dict[Any, Dict[str, Any]] = {}
    anonymous: List[Dict[str, Any]] = []
    for source in [get_items(rest_players), get_items(gsp_squad)]:
        for row in source:
            if not isinstance(row, dict):
                continue
            pid = row.get("player_id")
            if pid is None:
                anonymous.append(normalize_player(row))
                continue
            if pid not in merged:
                merged[pid] = dict(row)
            else:
                for k, v in row.items():
                    if merged[pid].get(k) in (None, "", [], {}):
                        merged[pid][k] = v
    players = [normalize_player(r) for r in merged.values()] + anonymous
    players.sort(key=lambda x: (x.get("family") or "", -(x.get("rating") or 0), x.get("name") or ""))
    return players


def squad_metrics(players: List[Dict[str, Any]]) -> Dict[str, Any]:
    available = [p for p in players if not p.get("injured") and not p.get("banned")]
    ratings = sorted([p["rating"] for p in available if p.get("rating") is not None], reverse=True)
    by_family: Dict[str, List[Dict[str, Any]]] = defaultdict(list)
    for p in available:
        by_family[p.get("family") or "unknown"].append(p)

    depth = {}
    for family in ["GK", "DF", "MF", "FW", "unknown"]:
        fam_players = by_family.get(family, [])
        fam_ratings = [p["rating"] for p in fam_players if p.get("rating") is not None]
        depth[family] = {
            "available": len(fam_players),
            "target": TARGET_DEPTH.get(family, 0),
            "gap": len(fam_players) - TARGET_DEPTH.get(family, 0),
            "avg_rating": round(mean(fam_ratings), 2) if fam_ratings else None,
            "best_rating": max(fam_ratings) if fam_ratings else None,
        }

    # Base de competitividad propia
    avg_rating = round(mean(ratings), 2) if ratings else None
    top11 = round(mean(ratings[:11]), 2) if len(ratings) >= 11 else (round(mean(ratings), 2) if ratings else None)
    top18 = round(mean(ratings[:18]), 2) if len(ratings) >= 18 else (round(mean(ratings), 2) if ratings else None)
    availability_issues = len([p for p in players if p.get("injured") or p.get("banned")])

    depth_ok_count = sum(1 for f in ["GK", "DF", "MF", "FW"] if depth[f]["gap"] >= 0)
    depth_score = round(depth_ok_count / 4 * 100, 1)

    return {
        "players_total": len(players),
        "players_available": len(available),
        "avg_rating_available": avg_rating,
        "top11_avg_rating": top11,
        "top18_avg_rating": top18,
        "availability_issues": availability_issues,
        "depth": depth,
        "depth_score": depth_score,
    }


def get_table_row_value(row: Dict[str, Any], *names: str) -> Optional[float]:
    for name in names:
        if row.get(name) is not None:
            return to_float(row.get(name))
    return None


def club_name_from_row(row: Dict[str, Any], club_details_item: Optional[Dict[str, Any]] = None) -> str:
    for source in [row, club_details_item or {}]:
        name = first_non_empty(source.get("club_name"), source.get("name"), source.get("team"), source.get("club"))
        if name:
            return str(name)
    return str(row.get("club_id", "Sin nombre"))


def fetch_club_bundle(client: SoccerverseClient, club_id: int, season_id: Optional[int]) -> Dict[str, Any]:
    bundle: Dict[str, Any] = {"club_id": club_id}
    calls = [
        safe_call("club_details_rest", client.rest_all_pages, "/clubs/detailed", {"club_id": club_id}, 100),
        safe_call("players_detailed_rest", client.rest_all_pages, "/players/detailed", {"club_id": club_id, "include_loaned": True}, 100),
        safe_call("squad_gsp", client.gsp, "get_squad", {"club_id": club_id}),
        safe_call("club_tactics_gsp", client.gsp, "get_club_tactics", {"club_id": club_id}),
        safe_call("next_fixture_gsp", client.gsp, "get_clubs_next_fixture", {"club_id": club_id}),
        safe_call("last_fixture_gsp", client.gsp, "get_clubs_last_fixture", {"club_id": club_id}),
    ]
    if season_id is not None:
        calls.append(safe_call("club_schedule_gsp", client.gsp, "get_club_schedule", {"club_id": club_id, "season_id": season_id}))
        calls.append(safe_call("transfer_counts_rest", client.rest_get, "/transfers/counts", {"club_id": club_id, "season_id": season_id}))
    for label, payload in calls:
        bundle[label] = payload
    players = merge_squad(bundle.get("players_detailed_rest"), bundle.get("squad_gsp"))
    bundle["players_normalized"] = players
    bundle["squad_metrics"] = squad_metrics(players)
    return bundle


def percentile_rank(values: List[float], value: Optional[float], higher_is_better: bool = True) -> Optional[float]:
    vals = [v for v in values if v is not None]
    if value is None or not vals:
        return None
    if len(vals) == 1:
        return 100.0
    if higher_is_better:
        count = sum(1 for v in vals if v <= value)
    else:
        count = sum(1 for v in vals if v >= value)
    return round(100 * (count - 1) / (len(vals) - 1), 1)


def evaluate_promotion(club_id: int, league_rows: List[Dict[str, Any]], club_bundles: Dict[int, Dict[str, Any]]) -> Dict[str, Any]:
    table_by_id = {r.get("club_id"): r for r in league_rows if isinstance(r, dict) and r.get("club_id") is not None}
    metrics_by_id = {cid: bundle.get("squad_metrics", {}) for cid, bundle in club_bundles.items()}

    points_values = [get_table_row_value(r, "points", "pts") for r in league_rows if isinstance(r, dict)]
    gd_values = [get_table_row_value(r, "goal_difference", "gd", "goals_diff") for r in league_rows if isinstance(r, dict)]
    top11_values = [m.get("top11_avg_rating") for m in metrics_by_id.values()]
    top18_values = [m.get("top18_avg_rating") for m in metrics_by_id.values()]
    avg_values = [m.get("avg_rating_available") for m in metrics_by_id.values()]
    depth_values = [m.get("depth_score") for m in metrics_by_id.values()]

    rows: List[Dict[str, Any]] = []
    for cid, bundle in club_bundles.items():
        table_row = table_by_id.get(cid, {})
        club_details_item = (get_items(bundle.get("club_details_rest")) or [{}])[0]
        m = metrics_by_id.get(cid, {})
        points = get_table_row_value(table_row, "points", "pts")
        gd = get_table_row_value(table_row, "goal_difference", "gd", "goals_diff")
        played = get_table_row_value(table_row, "played", "p", "matches_played")
        position = get_table_row_value(table_row, "position", "pos", "rank")

        # Score compuesto orientativo con datos relativos de división.
        components = {
            "points_pct": percentile_rank(points_values, points, True),
            "gd_pct": percentile_rank(gd_values, gd, True),
            "top11_pct": percentile_rank(top11_values, m.get("top11_avg_rating"), True),
            "top18_pct": percentile_rank(top18_values, m.get("top18_avg_rating"), True),
            "avg_rating_pct": percentile_rank(avg_values, m.get("avg_rating_available"), True),
            "depth_pct": percentile_rank(depth_values, m.get("depth_score"), True),
        }
        weights = {
            "points_pct": 0.30,
            "gd_pct": 0.10,
            "top11_pct": 0.25,
            "top18_pct": 0.15,
            "avg_rating_pct": 0.10,
            "depth_pct": 0.10,
        }
        valid_components = {k: v for k, v in components.items() if v is not None}
        if valid_components:
            total_weight = sum(weights[k] for k in valid_components)
            promotion_score = round(sum(valid_components[k] * weights[k] for k in valid_components) / total_weight, 1)
        else:
            promotion_score = None

        rows.append({
            "club_id": cid,
            "club_name": club_name_from_row(table_row, club_details_item),
            "table_position": position,
            "played": played,
            "points": points,
            "goal_difference": gd,
            "players_total": m.get("players_total"),
            "players_available": m.get("players_available"),
            "avg_rating_available": m.get("avg_rating_available"),
            "top11_avg_rating": m.get("top11_avg_rating"),
            "top18_avg_rating": m.get("top18_avg_rating"),
            "depth_score": m.get("depth_score"),
            "availability_issues": m.get("availability_issues"),
            "promotion_score": promotion_score,
            **components,
        })

    rows.sort(key=lambda r: (-(r.get("promotion_score") or -1), r.get("table_position") if r.get("table_position") is not None else 999))
    for i, row in enumerate(rows, start=1):
        row["promotion_score_rank"] = i

    own = next((r for r in rows if r["club_id"] == club_id), None)
    if own is None:
        category = "No evaluable"
        message = "No se ha encontrado el club objetivo entre los equipos evaluados de la división."
    else:
        score = own.get("promotion_score") or 0
        rank = own.get("promotion_score_rank")
        n = len(rows)
        if rank <= max(2, round(n * 0.20)) and score >= 70:
            category = "Alta"
            message = "El equipo aparece entre los candidatos fuertes de la división según el score compuesto."
        elif rank <= max(4, round(n * 0.40)) and score >= 55:
            category = "Media"
            message = "El equipo tiene opciones competitivas, aunque no destaca claramente sobre todos los rivales directos."
        elif score >= 40:
            category = "Condicionada"
            message = "El ascenso parece depender de mejorar resultados, plantilla o profundidad frente a rivales superiores."
        else:
            category = "Baja"
            message = "Los datos comparativos actuales no sitúan al equipo entre los principales candidatos al ascenso."

    return {
        "own_club_id": club_id,
        "own_assessment": own,
        "promotion_category": category,
        "message": message,
        "ranking": rows,
        "methodology": {
            "description": "Score orientativo relativo a los equipos de la división.",
            "weights": {
                "points_pct": "30% si hay datos de clasificación",
                "goal_difference_pct": "10% si hay datos de clasificación",
                "top11_rating_pct": "25%",
                "top18_rating_pct": "15%",
                "avg_rating_pct": "10%",
                "depth_score_pct": "10%",
            },
            "limitations": [
                "No interpreta reglas específicas de ascenso/playoff si no están explícitas en los datos.",
                "No usa datos externos de rivales fuera de los equipos detectados en la misma tabla/división.",
                "La calidad del análisis depende de que las APIs devuelvan datos completos de plantilla y clasificación.",
            ],
        },
    }


def write_csv(path: Path, rows: List[Dict[str, Any]], fieldnames: Optional[List[str]] = None) -> None:
    if fieldnames is None:
        keys = []
        for row in rows:
            for k in row.keys():
                if k not in keys:
                    keys.append(k)
        fieldnames = keys
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def detect_formations(data: Any) -> List[str]:
    pattern = re.compile(r"\b\d-\d(?:-\d){0,3}\b")
    found = set()
    def walk(value: Any):
        if isinstance(value, dict):
            for k, v in value.items():
                if "formation" in str(k).lower() or "tactic" in str(k).lower() or "formacion" in str(k).lower():
                    if isinstance(v, (str, int, float)):
                        found.update(pattern.findall(str(v)))
                walk(v)
        elif isinstance(value, list):
            for x in value:
                walk(x)
        elif isinstance(value, str):
            found.update(pattern.findall(value))
    walk(data)
    return sorted(found)


def tactical_recommendations_for_own(bundle: Dict[str, Any], valid_formations: List[str]) -> List[Dict[str, Any]]:
    metrics = bundle.get("squad_metrics", {})
    depth = metrics.get("depth", {})
    if not valid_formations:
        return [{
            "formation": None,
            "play_style": "Normal",
            "fit_score": None,
            "confidence": "Baja",
            "recommendation": "No se recomienda formación porque no se han proporcionado o detectado formaciones válidas.",
        }]

    def score(formation: str) -> float:
        nums = [int(x) for x in formation.split("-") if x.isdigit()]
        if not nums:
            return 0.0
        defenders = nums[0]
        midfielders = sum(nums[1:-1]) if len(nums) >= 3 else (nums[1] if len(nums) >= 2 else 0)
        forwards = nums[-1] if len(nums) >= 2 else 0
        req = {"GK": 1, "DF": defenders, "MF": midfielders, "FW": forwards}
        parts = []
        for family, needed in req.items():
            available = depth.get(family, {}).get("available", 0)
            parts.append(1 if available >= needed else max(0, available / needed if needed else 0))
        return round(mean(parts) * 100, 1)

    rows = []
    for formation in valid_formations:
        fit = score(formation)
        nums = [int(x) for x in formation.split("-") if x.isdigit()]
        defenders = nums[0] if nums else 0
        forwards = nums[-1] if len(nums) >= 2 else 0
        midfielders = sum(nums[1:-1]) if len(nums) >= 3 else (nums[1] if len(nums) >= 2 else 0)
        if defenders >= 5:
            style = "Defensivo"
        elif midfielders >= 4:
            style = "Pases"
        elif forwards >= 2 and defenders >= 4:
            style = "Contraataque"
        elif forwards >= 3:
            style = "Ofensivo"
        else:
            style = "Normal"
        rows.append({
            "formation": formation,
            "play_style": style if style in VALID_PLAY_STYLES else "Normal",
            "fit_score": fit,
            "confidence": "Alta" if fit >= 90 else "Media" if fit >= 70 else "Baja",
            "recommendation": f"Usar {formation} con estilo {style} si el rival y la disponibilidad lo permiten.",
        })
    rows.sort(key=lambda r: r["fit_score"], reverse=True)
    return rows[:5]


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Analiza un club de Soccerverse frente a equipos de su misma división.")
    parser.add_argument("--club-id", type=int, default=9401)
    parser.add_argument("--output-dir", default="analisis_division_9401")
    parser.add_argument("--valid-formations", default="", help="Formaciones válidas separadas por coma")
    parser.add_argument("--max-teams", type=int, default=40, help="Límite de equipos de la división a consultar")
    parser.add_argument("--max-pages", type=int, default=20)
    args = parser.parse_args(list(argv) if argv is not None else None)

    output_dir = Path(args.output_dir)
    ensure_dir(output_dir)
    client = SoccerverseClient(max_pages=args.max_pages)

    export: Dict[str, Any] = {
        "metadata": {
            "generated_at_utc": utc_now_iso(),
            "club_id": args.club_id,
            "sources": {"rest": REST_BASE, "gsp": GSP_URL},
        }
    }

    # Temporada.
    _, seasons = safe_call("seasons", client.gsp, "get_seasons", {})
    season_id = active_season_id(seasons)
    export["seasons"] = seasons
    export["metadata"]["selected_season_id"] = season_id

    # Club objetivo: datos mínimos para detectar liga.
    own_details = client.rest_all_pages("/clubs/detailed", {"club_id": args.club_id}, 100)
    own_league = client.gsp("get_clubs_league", {"club_id": args.club_id})
    league_id = detect_league_id(own_details, own_league)

    if league_id is None:
        # Fallback: si no se detecta liga, guardamos solo análisis propio.
        own_bundle = fetch_club_bundle(client, args.club_id, season_id)
        export["own_club"] = own_bundle
        export["league_detection_error"] = "No se pudo detectar league_id desde club_details o get_clubs_league."
        final_json = output_dir / "division_analysis_9401.json"
        final_json.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"No se pudo detectar la liga. JSON parcial generado en: {final_json}")
        return 0

    # Tabla de liga/división.
    league_table = client.gsp("get_league_table", {"league_id": league_id})
    league_rows = [r for r in get_items(league_table) if isinstance(r, dict)]
    ctx = detect_competition_context(args.club_id, league_table, own_details)

    # Equipos de la misma división detectados en la tabla.
    club_ids = []
    for row in league_rows:
        cid = row.get("club_id")
        if isinstance(cid, int) and cid not in club_ids:
            club_ids.append(cid)
    if args.club_id not in club_ids:
        club_ids.insert(0, args.club_id)
    club_ids = club_ids[:args.max_teams]

    bundles: Dict[int, Dict[str, Any]] = {}
    for cid in club_ids:
        bundles[cid] = fetch_club_bundle(client, cid, season_id)

    evaluation = evaluate_promotion(args.club_id, league_rows, bundles)

    # Formaciones válidas: explícitas o detectadas del club objetivo.
    valid_formations = [x.strip() for x in args.valid_formations.split(",") if x.strip()]
    if not valid_formations:
        valid_formations = detect_formations(bundles.get(args.club_id, {}))
    tactics = tactical_recommendations_for_own(bundles.get(args.club_id, {}), valid_formations)

    export.update({
        "detected_context": {
            "league_id": league_id,
            "country_id": ctx.get("country_id"),
            "division": ctx.get("division"),
            "season_id": ctx.get("season_id") or season_id,
            "teams_detected": len(club_ids),
        },
        "league_table_gsp": league_table,
        "club_ids_same_division": club_ids,
        "clubs": bundles,
        "promotion_evaluation": evaluation,
        "valid_formations_used": valid_formations,
        "tactical_recommendations": tactics,
    })

    # Ficheros de salida.
    final_json = output_dir / "division_analysis_9401.json"
    final_json.write_text(json.dumps(export, ensure_ascii=False, indent=2), encoding="utf-8")

    write_csv(output_dir / "01_ranking_ascenso_division.csv", evaluation.get("ranking", []))

    # Tabla de plantilla del club objetivo.
    own_players = bundles.get(args.club_id, {}).get("players_normalized", [])
    write_csv(output_dir / "02_plantilla_equipo_objetivo.csv", own_players)

    # Métricas por equipo.
    metrics_rows = []
    for cid, bundle in bundles.items():
        item = (get_items(bundle.get("club_details_rest")) or [{}])[0]
        metrics_rows.append({"club_id": cid, "club_name": club_name_from_row({}, item), **bundle.get("squad_metrics", {})})
    # Aplanar profundidad para CSV.
    flat_metrics = []
    for r in metrics_rows:
        row = {k: v for k, v in r.items() if k != "depth"}
        for fam, vals in r.get("depth", {}).items():
            row[f"{fam}_available"] = vals.get("available")
            row[f"{fam}_gap"] = vals.get("gap")
            row[f"{fam}_avg_rating"] = vals.get("avg_rating")
        flat_metrics.append(row)
    write_csv(output_dir / "03_metricas_plantilla_por_equipo.csv", flat_metrics)

    write_csv(output_dir / "04_recomendaciones_tacticas.csv", tactics)

    # Informe md.
    own = evaluation.get("own_assessment") or {}
    lines = [
        "# Análisis de ascenso Soccerverse - División del club 9401",
        "",
        f"- Club objetivo: **{args.club_id}**",
        f"- League ID detectada: **{league_id}**",
        f"- Equipos evaluados: **{len(club_ids)}**",
        f"- Categoría de ascenso: **{evaluation.get('promotion_category')}**",
        f"- Mensaje: {evaluation.get('message')}",
        f"- Ranking score de ascenso: **{own.get('promotion_score_rank')}**",
        f"- Score de ascenso: **{own.get('promotion_score')}**",
        "",
        "## Top candidatos por score compuesto",
        "",
        "| Rank | Club ID | Club | Puntos | Top11 | Top18 | Profundidad | Score |",
        "|---:|---:|---|---:|---:|---:|---:|---:|",
    ]
    for r in evaluation.get("ranking", [])[:10]:
        lines.append(
            f"| {r.get('promotion_score_rank')} | {r.get('club_id')} | {r.get('club_name')} | "
            f"{r.get('points')} | {r.get('top11_avg_rating')} | {r.get('top18_avg_rating')} | "
            f"{r.get('depth_score')} | {r.get('promotion_score')} |"
        )
    lines.extend([
        "",
        "## Recomendaciones tácticas del club objetivo",
        "",
    ])
    for t in tactics:
        lines.append(f"- **{t.get('formation') or 'Sin formación'} / {t.get('play_style')}**: {t.get('recommendation')} Fit: {t.get('fit_score')}")
    lines.extend([
        "",
        "## Limitaciones metodológicas",
        "",
        "- El score no interpreta reglas de playoff o plazas exactas de ascenso si no están en los datos.",
        "- La comparación depende de que las APIs devuelvan plantillas y tabla de liga completas.",
        "- Las recomendaciones tácticas solo usan formaciones proporcionadas o detectadas; no se inventan nuevas formaciones.",
    ])
    (output_dir / "05_informe_ascenso_division.md").write_text("\n".join(lines), encoding="utf-8")

    print(json.dumps({
        "output_dir": str(output_dir),
        "league_id": league_id,
        "teams_evaluated": len(club_ids),
        "promotion_category": evaluation.get("promotion_category"),
        "own_score": own.get("promotion_score"),
        "own_rank": own.get("promotion_score_rank"),
        "files": [
            "division_analysis_9401.json",
            "01_ranking_ascenso_division.csv",
            "02_plantilla_equipo_objetivo.csv",
            "03_metricas_plantilla_por_equipo.csv",
            "04_recomendaciones_tacticas.csv",
            "05_informe_ascenso_division.md",
        ],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
