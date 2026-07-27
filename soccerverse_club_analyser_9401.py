#!/usr/bin/env python3
"""
soccerverse_club_analyser_9401.py

Segundo script para analizar el JSON generado por soccerverse_club_export_9401.py.

Objetivos:
1. Leer automáticamente el JSON del club.
2. Generar tablas de plantilla.
3. Calcular profundidad por posición.
4. Detectar carencias de plantilla.
5. Evaluar posibilidades de ascenso.
6. Generar recomendaciones tácticas usando únicamente formaciones válidas aportadas por el usuario
   o detectadas en el JSON fuente.

Uso básico:
    python soccerverse_club_analyser_9401.py --input soccerverse_club_9401.json

Uso recomendado con carpeta de salida:
    python soccerverse_club_analyser_9401.py --input soccerverse_club_9401.json --output-dir analisis_9401

Uso con formaciones válidas explícitas:
    python soccerverse_club_analyser_9401.py --input soccerverse_club_9401.json --valid-formations "4-4-2,4-3-3,4-2-3-1"

Uso con fichero de formaciones válidas:
    python soccerverse_club_analyser_9401.py --input soccerverse_club_9401.json --formations-file valid_formations.json

Formato esperado de valid_formations.json:
    ["4-4-2", "4-3-3", "4-2-3-1"]

Notas importantes:
- El script NO inventa formaciones.
- Si no se proporciona una lista validada, solo usará formaciones que aparezcan en el JSON del club.
- Los estilos de juego se restringen a los estilos de Soccerverse usados en tus análisis:
  Normal, Defensivo, Ofensivo, Pases, Contraataque y Balón Largo.
"""

from __future__ import annotations

import argparse
import csv
import json
import math
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, asdict
from pathlib import Path
from statistics import mean
from typing import Any, Dict, Iterable, List, Optional, Tuple

VALID_PLAY_STYLES = ["Normal", "Defensivo", "Ofensivo", "Pases", "Contraataque", "Balón Largo"]

# Mapeo flexible de posiciones. Soccerverse puede devolver posiciones como texto, número o lista.
# El script conserva el valor raw y lo agrupa en familias tácticas para análisis.
POSITION_NUMBER_MAP = {
    0: "GK",
    1: "GK",
    2: "DF",
    3: "DF",
    4: "DF",
    5: "MF",
    6: "MF",
    7: "MF",
    8: "MF",
    9: "FW",
    10: "FW",
    11: "FW",
}

POSITION_FAMILY_KEYWORDS = {
    "GK": ["GK", "PORT", "GOAL", "KEEPER", "POR"],
    "DF": ["DF", "DEF", "CB", "DC", "LB", "RB", "LWB", "RWB", "CENTRAL", "BACK"],
    "MF": ["MF", "MID", "MC", "CM", "DM", "CDM", "AM", "CAM", "MCO", "MED"],
    "FW": ["FW", "ST", "CF", "DEL", "FWD", "W", "LW", "RW", "EXT", "ATT"],
}

# Objetivos mínimos orientativos para competir por ascenso.
# No son reglas oficiales de Soccerverse, son criterios analíticos configurables.
DEFAULT_TARGET_DEPTH = {
    "GK": 2,
    "DF": 7,
    "MF": 7,
    "FW": 4,
}

DEFAULT_MIN_STARTER_RATING_BY_FAMILY = {
    "GK": 55,
    "DF": 55,
    "MF": 55,
    "FW": 55,
}

DEFAULT_MIN_AVG_RATING_PROMOTION = 58
DEFAULT_MIN_TOP11_AVG_PROMOTION = 62


@dataclass
class Player:
    player_id: Optional[int]
    name: str
    age: Optional[float]
    raw_position: str
    family: str
    rating: Optional[float]
    rating_gk: Optional[float]
    rating_tackling: Optional[float]
    rating_passing: Optional[float]
    rating_shooting: Optional[float]
    rating_stamina: Optional[float]
    rating_aggression: Optional[float]
    fitness: Optional[float]
    morale: Optional[float]
    value: Optional[float]
    wages: Optional[float]
    contract: Optional[float]
    injured: bool
    banned: bool
    loaned_to_club: Optional[str]
    source: str


def load_json(path: Path) -> Dict[str, Any]:
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def ensure_dir(path: Path) -> None:
    path.mkdir(parents=True, exist_ok=True)


def get_nested_items(payload: Any) -> List[Any]:
    """Extrae listas en estructuras típicas del exportador: items o data."""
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


def first_non_empty(*values: Any) -> Any:
    for v in values:
        if v not in (None, "", [], {}):
            return v
    return None


def to_float(value: Any) -> Optional[float]:
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        return float(value)
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        cleaned = value.replace("%", "").replace(",", ".").strip()
        try:
            return float(cleaned)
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


def normalize_position(raw: Any) -> Tuple[str, str]:
    """Devuelve (raw_as_text, family)."""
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


def detect_player_name(row: Dict[str, Any]) -> str:
    return str(first_non_empty(
        row.get("name"),
        row.get("player_name"),
        row.get("fullname"),
        row.get("full_name"),
        row.get("surname"),
        row.get("player_id"),
        "Sin nombre",
    ))


def row_to_player(row: Dict[str, Any], source: str) -> Player:
    raw_pos = first_non_empty(row.get("positions"), row.get("position"), row.get("preferred_position"), row.get("position_id"))
    raw_position, family = normalize_position(raw_pos)

    return Player(
        player_id=row.get("player_id") if isinstance(row.get("player_id"), int) else None,
        name=detect_player_name(row),
        age=to_float(first_non_empty(row.get("age"), row.get("Age"))),
        raw_position=raw_position,
        family=family,
        rating=to_float(first_non_empty(row.get("rating"), row.get("overall"), row.get("Rating"))),
        rating_gk=to_float(row.get("rating_gk")),
        rating_tackling=to_float(row.get("rating_tackling")),
        rating_passing=to_float(row.get("rating_passing")),
        rating_shooting=to_float(row.get("rating_shooting")),
        rating_stamina=to_float(row.get("rating_stamina")),
        rating_aggression=to_float(row.get("rating_aggression")),
        fitness=to_float(row.get("fitness")),
        morale=to_float(row.get("morale")),
        value=to_float(first_non_empty(row.get("value_svc"), row.get("value"))),
        wages=to_float(first_non_empty(row.get("wages_svc"), row.get("wages"), row.get("wage_svc"), row.get("wage"))),
        contract=to_float(row.get("contract")),
        injured=to_bool(row.get("injured")),
        banned=to_bool(row.get("banned")),
        loaned_to_club=str(row.get("loaned_to_club")) if row.get("loaned_to_club") not in (None, "") else None,
        source=source,
    )


def merge_players(data: Dict[str, Any]) -> List[Player]:
    """Une jugadores REST y GSP priorizando no duplicar por player_id."""
    raw_sources = [
        ("REST detailed", get_nested_items(data.get("players_detailed_rest"))),
        ("REST basic", get_nested_items(data.get("players_basic_rest"))),
        ("GSP squad", get_nested_items(data.get("squad_gsp"))),
    ]

    merged_rows: Dict[int, Dict[str, Any]] = {}
    without_id: List[Player] = []

    for source, rows in raw_sources:
        for row in rows:
            if not isinstance(row, dict):
                continue
            pid = row.get("player_id")
            if isinstance(pid, int):
                if pid not in merged_rows:
                    merged_rows[pid] = dict(row)
                    merged_rows[pid]["_source"] = source
                else:
                    # Completa huecos pero no pisa valores existentes útiles.
                    for k, v in row.items():
                        if merged_rows[pid].get(k) in (None, "", [], {}):
                            merged_rows[pid][k] = v
                    merged_rows[pid]["_source"] += f" + {source}"
            else:
                without_id.append(row_to_player(row, source))

    players = [row_to_player(row, row.get("_source", "merged")) for row in merged_rows.values()]
    players.extend(without_id)
    players.sort(key=lambda p: (p.family, -(p.rating or 0), p.name))
    return players


def write_csv(path: Path, rows: List[Dict[str, Any]], fieldnames: List[str]) -> None:
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def generate_squad_tables(players: List[Player], output_dir: Path) -> None:
    rows = [asdict(p) for p in players]
    fields = [
        "player_id", "name", "age", "raw_position", "family", "rating",
        "rating_gk", "rating_tackling", "rating_passing", "rating_shooting",
        "rating_stamina", "rating_aggression", "fitness", "morale", "value",
        "wages", "contract", "injured", "banned", "loaned_to_club", "source",
    ]
    write_csv(output_dir / "01_plantilla_completa.csv", rows, fields)

    available_rows = [r for r in rows if not r["injured"] and not r["banned"]]
    write_csv(output_dir / "02_plantilla_disponible.csv", available_rows, fields)

    top_rows = sorted(rows, key=lambda r: r.get("rating") or 0, reverse=True)[:25]
    write_csv(output_dir / "03_top_jugadores_rating.csv", top_rows, fields)


def calculate_depth(players: List[Player], targets: Dict[str, int]) -> List[Dict[str, Any]]:
    by_family: Dict[str, List[Player]] = defaultdict(list)
    for p in players:
        by_family[p.family].append(p)

    rows: List[Dict[str, Any]] = []
    for family in ["GK", "DF", "MF", "FW", "unknown"]:
        plist = by_family.get(family, [])
        available = [p for p in plist if not p.injured and not p.banned]
        ratings = [p.rating for p in plist if p.rating is not None]
        available_ratings = [p.rating for p in available if p.rating is not None]
        target = targets.get(family, 0)
        rows.append({
            "position_family": family,
            "players_total": len(plist),
            "players_available": len(available),
            "target_depth": target,
            "gap_vs_target": len(available) - target,
            "avg_rating_total": round(mean(ratings), 2) if ratings else None,
            "avg_rating_available": round(mean(available_ratings), 2) if available_ratings else None,
            "best_rating": max(ratings) if ratings else None,
            "weakest_rating": min(ratings) if ratings else None,
        })
    return rows


def detect_gaps(depth_rows: List[Dict[str, Any]], players: List[Player], min_rating_by_family: Dict[str, int]) -> List[Dict[str, Any]]:
    gaps: List[Dict[str, Any]] = []

    for row in depth_rows:
        family = row["position_family"]
        if family == "unknown":
            continue
        gap = row["gap_vs_target"]
        avg_rating = row["avg_rating_available"]
        min_rating = min_rating_by_family.get(family, 0)

        if gap < 0:
            gaps.append({
                "area": family,
                "severity": "Alta" if gap <= -2 else "Media",
                "issue": f"Profundidad insuficiente: faltan {abs(gap)} jugadores disponibles vs objetivo.",
                "recommendation": "Priorizar fichaje o cesión para cubrir rotación y sanciones/lesiones.",
            })
        if avg_rating is not None and avg_rating < min_rating:
            gaps.append({
                "area": family,
                "severity": "Media",
                "issue": f"Rating medio disponible bajo ({avg_rating}) frente al umbral analítico {min_rating}.",
                "recommendation": "Buscar mejora de calidad para titulares o primer recambio.",
            })

    unavailable = [p for p in players if p.injured or p.banned]
    if unavailable:
        gaps.append({
            "area": "Disponibilidad",
            "severity": "Media",
            "issue": f"Hay {len(unavailable)} jugadores lesionados o sancionados.",
            "recommendation": "Ajustar rotación y evitar sobrecargar posiciones con menos alternativas.",
        })

    unknown = [p for p in players if p.family == "unknown"]
    if unknown:
        gaps.append({
            "area": "Datos",
            "severity": "Baja",
            "issue": f"Hay {len(unknown)} jugadores con posición no interpretada por el script.",
            "recommendation": "Revisar el campo de posición raw y ampliar el mapeo si es necesario.",
        })

    return gaps


def promotion_assessment(players: List[Player], depth_rows: List[Dict[str, Any]], data: Dict[str, Any]) -> Dict[str, Any]:
    available = [p for p in players if not p.injured and not p.banned and p.rating is not None]
    ratings = sorted([p.rating for p in available if p.rating is not None], reverse=True)
    squad_avg = round(mean(ratings), 2) if ratings else None
    top11_avg = round(mean(ratings[:11]), 2) if len(ratings) >= 11 else (round(mean(ratings), 2) if ratings else None)

    depth_score = 0
    max_depth_score = 4
    for row in depth_rows:
        if row["position_family"] in DEFAULT_TARGET_DEPTH and row["gap_vs_target"] >= 0:
            depth_score += 1

    quality_score = 0
    if squad_avg is not None and squad_avg >= DEFAULT_MIN_AVG_RATING_PROMOTION:
        quality_score += 1
    if top11_avg is not None and top11_avg >= DEFAULT_MIN_TOP11_AVG_PROMOTION:
        quality_score += 1

    availability_score = 1 if len([p for p in players if p.injured or p.banned]) <= 2 else 0
    total_score = depth_score + quality_score + availability_score
    max_score = max_depth_score + 2 + 1
    pct = round(100 * total_score / max_score, 1) if max_score else 0

    if pct >= 75:
        category = "Alta"
        message = "La plantilla presenta una base competitiva para pelear el ascenso, condicionada al calendario y a la gestión de fitness."
    elif pct >= 55:
        category = "Media"
        message = "La plantilla puede competir por la zona alta, pero necesita corregir carencias claras para sostener una candidatura de ascenso."
    else:
        category = "Baja/Condicionada"
        message = "La plantilla parece necesitar refuerzos o una estrategia conservadora antes de considerarse candidata sólida al ascenso."

    return {
        "promotion_probability_category": category,
        "promotion_score_pct": pct,
        "squad_avg_rating_available": squad_avg,
        "top11_avg_rating_available": top11_avg,
        "depth_score": f"{depth_score}/{max_depth_score}",
        "quality_score": f"{quality_score}/2",
        "availability_score": f"{availability_score}/1",
        "message": message,
        "methodology_note": "Evaluación orientativa basada solo en datos del JSON: calidad media, top 11, profundidad por línea y disponibilidad. No usa datos externos de rivales salvo que estén incluidos en el JSON.",
    }


def extract_formations_from_json(data: Dict[str, Any]) -> List[str]:
    formations: set[str] = set()
    pattern = re.compile(r"\b\d-\d(?:-\d){0,3}\b")

    def walk(value: Any):
        if isinstance(value, dict):
            for k, v in value.items():
                key_text = str(k).lower()
                if "formation" in key_text or "formacion" in key_text or "tactic" in key_text:
                    if isinstance(v, (str, int, float)):
                        for match in pattern.findall(str(v)):
                            formations.add(match)
                walk(v)
        elif isinstance(value, list):
            for item in value:
                walk(item)
        elif isinstance(value, str):
            for match in pattern.findall(value):
                formations.add(match)

    walk(data.get("club_tactics_gsp", {}))
    walk(data.get("club_details_rest", {}))
    walk(data.get("club_state_gsp", {}))
    walk(data.get("club_extended_gsp", {}))
    return sorted(formations)


def load_valid_formations(args: argparse.Namespace, data: Dict[str, Any]) -> List[str]:
    formations: set[str] = set()

    if args.valid_formations:
        formations.update(x.strip() for x in args.valid_formations.split(",") if x.strip())

    if args.formations_file:
        fpath = Path(args.formations_file)
        if fpath.exists():
            loaded = json.loads(fpath.read_text(encoding="utf-8"))
            if isinstance(loaded, list):
                formations.update(str(x).strip() for x in loaded if str(x).strip())

    # Si no se proporcionan formaciones, usamos únicamente las detectadas en el JSON.
    if not formations:
        formations.update(extract_formations_from_json(data))

    return sorted(formations)


def formation_shape_score(formation: str, depth: Dict[str, int]) -> float:
    nums = [int(x) for x in formation.split("-") if x.isdigit()]
    if not nums:
        return 0.0
    defenders = nums[0] if len(nums) >= 1 else 0
    midfielders = sum(nums[1:-1]) if len(nums) >= 3 else (nums[1] if len(nums) >= 2 else 0)
    forwards = nums[-1] if len(nums) >= 2 else 0

    # Encaje aproximado con disponibilidad por línea.
    requirements = {"GK": 1, "DF": defenders, "MF": midfielders, "FW": forwards}
    score = 0.0
    for family, req in requirements.items():
        available = depth.get(family, 0)
        if available >= req:
            score += 1.0
        elif req > 0:
            score += max(0.0, available / req)
    return round(score / 4 * 100, 1)


def tactical_recommendations(players: List[Player], valid_formations: List[str], depth_rows: List[Dict[str, Any]], gaps: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    depth_available = {r["position_family"]: int(r["players_available"]) for r in depth_rows}
    avg_by_family = {r["position_family"]: r["avg_rating_available"] for r in depth_rows}

    if not valid_formations:
        return [{
            "formation": None,
            "play_style": "Normal",
            "confidence": "Baja",
            "recommendation": "No se generan recomendaciones de formación porque no hay formaciones válidas proporcionadas ni detectadas en el JSON.",
            "reason": "Para cumplir el criterio de no inventar formaciones, añade --valid-formations o un valid_formations.json.",
        }]

    ranked = []
    for formation in valid_formations:
        ranked.append((formation, formation_shape_score(formation, depth_available)))
    ranked.sort(key=lambda x: x[1], reverse=True)

    severe_areas = {g["area"] for g in gaps if g.get("severity") == "Alta"}
    recommendations: List[Dict[str, Any]] = []

    for formation, score in ranked[:5]:
        nums = [int(x) for x in formation.split("-") if x.isdigit()]
        defenders = nums[0] if len(nums) >= 1 else 0
        forwards = nums[-1] if len(nums) >= 2 else 0
        midfielders = sum(nums[1:-1]) if len(nums) >= 3 else (nums[1] if len(nums) >= 2 else 0)

        if "DF" in severe_areas or defenders >= 5:
            style = "Defensivo"
            tactical_focus = "Proteger la línea defensiva, minimizar riesgos y priorizar solidez."
        elif depth_available.get("FW", 0) >= forwards + 1 and (avg_by_family.get("FW") or 0) >= (avg_by_family.get("DF") or 0):
            style = "Ofensivo"
            tactical_focus = "Aprovechar mayor disponibilidad/calidad ofensiva y buscar superioridad arriba."
        elif midfielders >= 4 and depth_available.get("MF", 0) >= midfielders + 1:
            style = "Pases"
            tactical_focus = "Controlar el partido desde el centro del campo y reducir pérdidas."
        elif defenders >= 4 and forwards >= 2:
            style = "Contraataque"
            tactical_focus = "Bloque equilibrado y salidas rápidas si el rival domina la posesión."
        else:
            style = "Normal"
            tactical_focus = "Mantener equilibrio general sin forzar una orientación extrema."

        if style not in VALID_PLAY_STYLES:
            style = "Normal"

        confidence = "Alta" if score >= 90 else "Media" if score >= 70 else "Baja"
        recommendations.append({
            "formation": formation,
            "play_style": style,
            "fit_score": score,
            "confidence": confidence,
            "recommendation": f"Usar {formation} con estilo {style}.",
            "reason": tactical_focus,
        })

    return recommendations


def write_markdown_report(
    output_path: Path,
    input_name: str,
    players: List[Player],
    depth_rows: List[Dict[str, Any]],
    gaps: List[Dict[str, Any]],
    promotion: Dict[str, Any],
    tactics: List[Dict[str, Any]],
    valid_formations: List[str],
) -> None:
    lines: List[str] = []
    lines.append(f"# Informe de análisis Soccerverse - {input_name}")
    lines.append("")
    lines.append("## 1. Resumen ejecutivo")
    lines.append("")
    lines.append(f"- Jugadores detectados: **{len(players)}**")
    lines.append(f"- Posibilidades de ascenso: **{promotion['promotion_probability_category']}**")
    lines.append(f"- Score orientativo de ascenso: **{promotion['promotion_score_pct']}%**")
    lines.append(f"- Mensaje: {promotion['message']}")
    lines.append("")

    lines.append("## 2. Profundidad por posición")
    lines.append("")
    lines.append("| Línea | Total | Disponibles | Objetivo | Gap | Rating medio disponible |")
    lines.append("|---|---:|---:|---:|---:|---:|")
    for row in depth_rows:
        lines.append(
            f"| {row['position_family']} | {row['players_total']} | {row['players_available']} | "
            f"{row['target_depth']} | {row['gap_vs_target']} | {row['avg_rating_available']} |"
        )
    lines.append("")

    lines.append("## 3. Carencias detectadas")
    lines.append("")
    if gaps:
        for g in gaps:
            lines.append(f"- **{g['severity']} - {g['area']}**: {g['issue']} Recomendación: {g['recommendation']}")
    else:
        lines.append("- No se detectan carencias críticas con los umbrales actuales.")
    lines.append("")

    lines.append("## 4. Evaluación de ascenso")
    lines.append("")
    lines.append(f"- Rating medio plantilla disponible: **{promotion['squad_avg_rating_available']}**")
    lines.append(f"- Rating medio top 11 disponible: **{promotion['top11_avg_rating_available']}**")
    lines.append(f"- Profundidad: **{promotion['depth_score']}**")
    lines.append(f"- Calidad: **{promotion['quality_score']}**")
    lines.append(f"- Disponibilidad: **{promotion['availability_score']}**")
    lines.append(f"- Nota metodológica: {promotion['methodology_note']}")
    lines.append("")

    lines.append("## 5. Formaciones válidas utilizadas")
    lines.append("")
    if valid_formations:
        for f in valid_formations:
            lines.append(f"- {f}")
    else:
        lines.append("- No se ha proporcionado ni detectado ninguna formación válida. No se inventan formaciones.")
    lines.append("")

    lines.append("## 6. Recomendaciones tácticas")
    lines.append("")
    for t in tactics:
        formation = t.get("formation") or "Sin formación"
        lines.append(f"- **{formation} / {t.get('play_style')}** ({t.get('confidence')}): {t.get('recommendation')} {t.get('reason')}")
    lines.append("")

    lines.append("## 7. Ficheros generados")
    lines.append("")
    lines.append("- `01_plantilla_completa.csv`")
    lines.append("- `02_plantilla_disponible.csv`")
    lines.append("- `03_top_jugadores_rating.csv`")
    lines.append("- `04_profundidad_por_posicion.csv`")
    lines.append("- `05_carencias_plantilla.csv`")
    lines.append("- `06_recomendaciones_tacticas.csv`")
    lines.append("- `07_resumen_analisis.json`")

    output_path.write_text("\n".join(lines), encoding="utf-8")


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Analiza el JSON de Soccerverse generado para un club.")
    parser.add_argument("--input", default="soccerverse_club_9401.json", help="JSON generado por soccerverse_club_export_9401.py")
    parser.add_argument("--output-dir", default="analisis_9401", help="Carpeta de salida para tablas e informe")
    parser.add_argument("--valid-formations", default="", help="Lista de formaciones válidas separadas por coma. Ejemplo: 4-4-2,4-3-3")
    parser.add_argument("--formations-file", default="", help="Fichero JSON con lista de formaciones válidas")
    parser.add_argument("--target-depth", default="", help="Override de profundidad objetivo. Ejemplo: GK=2,DF=8,MF=7,FW=4")
    args = parser.parse_args(list(argv) if argv is not None else None)

    input_path = Path(args.input)
    output_dir = Path(args.output_dir)
    ensure_dir(output_dir)

    data = load_json(input_path)
    players = merge_players(data)

    targets = dict(DEFAULT_TARGET_DEPTH)
    if args.target_depth:
        for part in args.target_depth.split(","):
            if "=" in part:
                k, v = part.split("=", 1)
                try:
                    targets[k.strip().upper()] = int(v.strip())
                except ValueError:
                    pass

    valid_formations = load_valid_formations(args, data)
    depth_rows = calculate_depth(players, targets)
    gaps = detect_gaps(depth_rows, players, DEFAULT_MIN_STARTER_RATING_BY_FAMILY)
    promotion = promotion_assessment(players, depth_rows, data)
    tactics = tactical_recommendations(players, valid_formations, depth_rows, gaps)

    generate_squad_tables(players, output_dir)
    write_csv(output_dir / "04_profundidad_por_posicion.csv", depth_rows, [
        "position_family", "players_total", "players_available", "target_depth", "gap_vs_target",
        "avg_rating_total", "avg_rating_available", "best_rating", "weakest_rating",
    ])
    write_csv(output_dir / "05_carencias_plantilla.csv", gaps, ["area", "severity", "issue", "recommendation"])
    write_csv(output_dir / "06_recomendaciones_tacticas.csv", tactics, [
        "formation", "play_style", "fit_score", "confidence", "recommendation", "reason",
    ])

    summary = {
        "input_file": str(input_path),
        "players_detected": len(players),
        "valid_formations_used": valid_formations,
        "depth": depth_rows,
        "gaps": gaps,
        "promotion_assessment": promotion,
        "tactical_recommendations": tactics,
    }
    (output_dir / "07_resumen_analisis.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    write_markdown_report(
        output_dir / "08_informe_analisis.md",
        input_path.name,
        players,
        depth_rows,
        gaps,
        promotion,
        tactics,
        valid_formations,
    )

    print(f"Análisis generado en: {output_dir}")
    print(json.dumps({
        "players_detected": len(players),
        "promotion": promotion,
        "valid_formations_used": valid_formations,
        "files": [
            "01_plantilla_completa.csv",
            "02_plantilla_disponible.csv",
            "03_top_jugadores_rating.csv",
            "04_profundidad_por_posicion.csv",
            "05_carencias_plantilla.csv",
            "06_recomendaciones_tacticas.csv",
            "07_resumen_analisis.json",
            "08_informe_analisis.md",
        ],
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
