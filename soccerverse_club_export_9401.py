#!/usr/bin/env python3
"""
soccerverse_club_export.py

Consulta las APIs públicas de Soccerverse para un club concreto y genera un JSON unificado
listo para análisis de plantilla, tácticas, calendario, clasificación, mercado y contexto.

Uso básico:
    python soccerverse_club_export.py --club-id 9401

Uso con fichero de salida:
    python soccerverse_club_export.py --club-id 9401 --output soccerverse_club_9401.json

Notas:
- Las APIs públicas documentadas son principalmente de lectura.
- Los importes raw de Soccerverse suelen venir escalados por 10.000. El script conserva
  los valores originales y añade campos *_svc cuando detecta claves monetarias habituales.
- Si Cloudflare bloquea tráfico automatizado, puedes usar la variable de entorno
  CLOUDFLARE_BYPASS_SECRET. No incluyas secretos en el código.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import sys
import time
from typing import Any, Dict, Iterable, List, Optional, Tuple

try:
    import requests
except ImportError as exc:
    raise SystemExit(
        "Falta la librería 'requests'. Instálala con: pip install requests"
    ) from exc


REST_BASE = "https://services.soccerverse.com/api"
GSP_URL = "https://services.soccerverse.com/gsp/"
MCP_URL = "https://mcp.soccerverse.io/mcp"
MONETARY_DIVISOR = 10_000

# Campos típicamente monetarios o de valor que conviene presentar también en SVC.
# Se mantiene el campo original para evitar perder precisión o asumir semántica incorrecta.
MONEY_KEY_HINTS = (
    "balance",
    "value",
    "wage",
    "wages",
    "price",
    "bid",
    "high_bid",
    "minimum_bid",
    "last_price",
    "earnings",
    "payout",
    "amount",
    "cost",
    "svc",
)


class SoccerverseClient:
    def __init__(self, rest_base: str = REST_BASE, gsp_url: str = GSP_URL, mcp_url: str = MCP_URL, pause: float = 0.15):
        self.rest_base = rest_base.rstrip("/")
        self.gsp_url = gsp_url
        self.mcp_url = mcp_url
        self.pause = pause
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": "soccerverse-club-export/1.0"})
        cf_secret = os.getenv("CLOUDFLARE_BYPASS_SECRET")
        if cf_secret:
            self.session.headers.update({"x-cf-bypass-secret": cf_secret})

    def _sleep(self) -> None:
        if self.pause > 0:
            time.sleep(self.pause)

    def rest_get(self, path: str, params: Optional[Dict[str, Any]] = None, timeout: int = 30) -> Dict[str, Any] | List[Any]:
        """GET REST con control básico de errores."""
        url = f"{self.rest_base}{path if path.startswith('/') else '/' + path}"
        self._sleep()
        response = self.session.get(url, params=params or {}, timeout=timeout)
        if response.status_code == 404:
            return {"_not_found": True, "status_code": 404, "url": response.url}
        response.raise_for_status()
        if "application/json" in response.headers.get("content-type", ""):
            return response.json()
        # Algunos dumps pueden devolver texto/CSV. Lo conservamos como texto.
        return {"_raw_text": response.text, "url": response.url}

    def rest_get_all_pages(
        self,
        path: str,
        params: Optional[Dict[str, Any]] = None,
        per_page: int = 100,
        max_pages: int = 20,
    ) -> Dict[str, Any]:
        """Recorre endpoints paginados que devuelven items/page/total_pages."""
        params = dict(params or {})
        params.setdefault("per_page", per_page)
        items: List[Any] = []
        first_payload: Optional[Dict[str, Any]] = None
        page = int(params.get("page", 1))

        while page <= max_pages:
            params["page"] = page
            payload = self.rest_get(path, params=params)
            if not isinstance(payload, dict):
                return {"items": payload, "_note": "Respuesta no paginada"}
            if first_payload is None:
                first_payload = payload
            page_items = payload.get("items")
            if isinstance(page_items, list):
                items.extend(page_items)
            else:
                # No tiene 'items', devolvemos respuesta tal cual.
                return payload
            total_pages = payload.get("total_pages")
            if not total_pages or page >= int(total_pages):
                break
            page += 1

        result = dict(first_payload or {})
        result["items"] = items
        result["_pages_fetched"] = page
        result["_max_pages"] = max_pages
        return result

    def gsp_call(self, method: str, params: Optional[Dict[str, Any]] = None, request_id: int = 1, timeout: int = 30) -> Dict[str, Any]:
        """Llama a GSP JSON-RPC y devuelve envelope + data desempaquetado."""
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": method,
            "params": params or {},
        }
        self._sleep()
        response = self.session.post(
            self.gsp_url,
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload),
            timeout=timeout,
        )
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

    def mcp_call(self, tool_name: str, arguments: Optional[Dict[str, Any]] = None, request_id: int = 1, timeout: int = 30) -> Dict[str, Any]:
        """Llama opcionalmente al servidor MCP público. Útil para herramientas de análisis/resolución."""
        payload = {
            "jsonrpc": "2.0",
            "id": request_id,
            "method": "tools/call",
            "params": {
                "name": tool_name,
                "arguments": arguments or {},
            },
        }
        self._sleep()
        response = self.session.post(
            self.mcp_url,
            headers={"Content-Type": "application/json"},
            data=json.dumps(payload),
            timeout=timeout,
        )
        response.raise_for_status()
        return response.json()


def utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).replace(microsecond=0).isoformat()


def is_money_key(key: str) -> bool:
    key_lower = key.lower()
    return any(hint in key_lower for hint in MONEY_KEY_HINTS)


def add_svc_fields(obj: Any) -> Any:
    """
    Añade campos *_svc para claves monetarias probables.
    No elimina ni modifica los valores originales.
    """
    if isinstance(obj, list):
        return [add_svc_fields(item) for item in obj]
    if isinstance(obj, dict):
        enriched: Dict[str, Any] = {}
        for key, value in obj.items():
            enriched[key] = add_svc_fields(value)
            if isinstance(value, int) and is_money_key(key) and not key.lower().endswith("_svc"):
                enriched[f"{key}_svc"] = round(value / MONETARY_DIVISOR, 4)
        return enriched
    return obj


def safe_get(client: SoccerverseClient, label: str, func, *args, **kwargs) -> Tuple[str, Any]:
    """Ejecuta una llamada y captura errores para que el JSON sea completo aunque falle un bloque."""
    try:
        return label, func(*args, **kwargs)
    except Exception as exc:  # noqa: BLE001
        return label, {
            "_error": str(exc),
            "_type": exc.__class__.__name__,
        }


def active_season_id(seasons_payload: Dict[str, Any]) -> Optional[int]:
    data = seasons_payload.get("data") if isinstance(seasons_payload, dict) else None
    if not isinstance(data, list):
        return None
    unfinished = [s for s in data if isinstance(s, dict) and s.get("finished") is False and s.get("season_id") is not None]
    if unfinished:
        return int(sorted(unfinished, key=lambda x: x.get("season_id", 0), reverse=True)[0]["season_id"])
    valid = [s for s in data if isinstance(s, dict) and s.get("season_id") is not None]
    if valid:
        return int(sorted(valid, key=lambda x: x.get("season_id", 0), reverse=True)[0]["season_id"])
    return None


def extract_league_ids(clubs_league_payload: Dict[str, Any], club_details_payload: Any) -> List[int]:
    ids: set[int] = set()

    def walk(value: Any) -> None:
        if isinstance(value, dict):
            for k, v in value.items():
                if k == "league_id" and isinstance(v, int):
                    ids.add(v)
                else:
                    walk(v)
        elif isinstance(value, list):
            for item in value:
                walk(item)

    walk(clubs_league_payload)
    walk(club_details_payload)
    return sorted(ids)


def export_club(club_id: int, include_mcp_analysis: bool = False, max_pages: int = 20) -> Dict[str, Any]:
    client = SoccerverseClient()

    result: Dict[str, Any] = {
        "metadata": {
            "generated_at_utc": utc_now_iso(),
            "club_id": club_id,
            "sources": {
                "datacentre_rest": REST_BASE,
                "gsp_json_rpc": GSP_URL,
                "mcp": MCP_URL,
            },
            "notes": [
                "Los valores originales se conservan sin modificar.",
                "Los campos *_svc son conversiones auxiliares cuando la clave parece monetaria.",
                "Algunos endpoints pueden devolver 404 si no existe información pública para ese club o temporada.",
            ],
        }
    }

    # 1. Temporadas y temporada activa
    _, seasons = safe_get(client, "seasons", client.gsp_call, "get_seasons", {})
    season_id = active_season_id(seasons) if isinstance(seasons, dict) else None
    result["seasons"] = seasons
    result["metadata"]["selected_season_id"] = season_id

    # 2. Datos base del club y plantilla
    calls: List[Tuple[str, Any]] = []
    calls.append(safe_get(client, "club_details_rest", client.rest_get_all_pages, "/clubs/detailed", {"club_id": club_id}, 100, max_pages))
    calls.append(safe_get(client, "club_market_rest", client.rest_get_all_pages, "/clubs", {"club_id": club_id}, 100, max_pages))
    calls.append(safe_get(client, "players_detailed_rest", client.rest_get_all_pages, "/players/detailed", {"club_id": club_id, "include_loaned": True}, 100, max_pages))
    calls.append(safe_get(client, "players_basic_rest", client.rest_get_all_pages, "/players", {"club_id": club_id}, 100, max_pages))

    # 3. Estado vivo GSP del club
    gsp_methods = [
        ("club_state_gsp", "get_club", {"club_id": club_id}),
        ("club_extended_gsp", "get_club_extended", {"club_id": club_id}),
        ("squad_gsp", "get_squad", {"club_id": club_id}),
        ("club_tactics_gsp", "get_club_tactics", {"club_id": club_id}),
        ("clubs_league_gsp", "get_clubs_league", {"club_id": club_id}),
        ("next_fixture_gsp", "get_clubs_next_fixture", {"club_id": club_id}),
        ("last_fixture_gsp", "get_clubs_last_fixture", {"club_id": club_id}),
        ("manager_history_by_club_gsp", "get_manager_history_by_club", {"club_id": club_id}),
        ("comp_history_by_club_gsp", "get_comp_history_by_club", {"club_id": club_id}),
        ("club_transfer_auctions_gsp", "get_clubs_transfer_auctions", {"club_id": club_id}),
        ("club_transfer_bids_gsp", "get_clubs_transfer_bids", {"club_id": club_id}),
        ("club_player_loan_offers_gsp", "get_clubs_player_loan_offers", {"club_id": club_id}),
    ]
    if season_id is not None:
        gsp_methods.extend([
            ("club_schedule_gsp", "get_club_schedule", {"club_id": club_id, "season_id": season_id}),
            ("club_balance_sheet_gsp", "get_club_balance_sheet", {"club_id": club_id, "season_id": season_id}),
        ])
    for label, method, params in gsp_methods:
        calls.append(safe_get(client, label, client.gsp_call, method, params))

    for label, payload in calls:
        result[label] = add_svc_fields(payload)

    # 4. REST dependiente de temporada
    if season_id is not None:
        season_calls = [
            safe_get(client, "club_balance_sheet_weeks_rest", client.rest_get, "/club_balance_sheet/weeks", {"club_id": club_id, "season_id": season_id}),
            safe_get(client, "transfer_counts_rest", client.rest_get, "/transfers/counts", {"club_id": club_id, "season_id": season_id}),
            safe_get(client, "loan_history_rest", client.rest_get_all_pages, "/players/loan_history", {"club_id": club_id, "season_id": season_id}, 100, max_pages),
            safe_get(client, "messages_rest", client.rest_get, "/messages", {"club_id": club_id, "season_id": season_id, "limit": 50}),
        ]
        for label, payload in season_calls:
            result[label] = add_svc_fields(payload)

    # 5. Liga y clasificación si encontramos league_id
    league_ids = extract_league_ids(result.get("clubs_league_gsp", {}), result.get("club_details_rest", {}))
    result["metadata"]["detected_league_ids"] = league_ids
    league_tables: Dict[str, Any] = {}
    for league_id in league_ids[:5]:
        label, payload = safe_get(client, f"league_table_gsp_{league_id}", client.gsp_call, "get_league_table", {"league_id": league_id})
        league_tables[str(league_id)] = add_svc_fields(payload)
    result["league_tables_gsp"] = league_tables

    # 6. Mercado, shares y dumps filtrados cuando existan filtros por club
    market_calls = [
        safe_get(client, "share_balances_rest", client.rest_get_all_pages, "/share_balances", {"club_id": club_id, "share_type": "club"}, 100, max_pages),
        safe_get(client, "share_trade_history_rest", client.rest_get_all_pages, "/share_trade_history", {"club_id": club_id, "per_page": 100}, 100, max_pages),
        safe_get(client, "trading_graph_rest_30d", client.rest_get, "/trading_graph", {"club_id": club_id, "time_range": "30d"}),
        safe_get(client, "shop_clubs_rest", client.rest_get_all_pages, "/shop/clubs", {"club_ids": club_id}, 100, max_pages),
        safe_get(client, "share_orders_club_dump_rest", client.rest_get, "/dumps/share_orders/clubs", {"ids": club_id}),
    ]
    for label, payload in market_calls:
        result[label] = add_svc_fields(payload)

    # 7. Análisis MCP opcional si el servidor devuelve información para este club
    if include_mcp_analysis:
        mcp_calls = [
            safe_get(client, "mcp_get_club_details", client.mcp_call, "get_club_details", {"club_id": club_id}),
            safe_get(client, "mcp_get_squad", client.mcp_call, "get_squad", {"club_id": club_id}),
            safe_get(client, "mcp_analyse_club", client.mcp_call, "analyse_club", {"club_id": club_id}),
        ]
        result["mcp"] = {label: payload for label, payload in mcp_calls}

    # 8. Resumen operativo mínimo para análisis rápido
    result["analysis_ready_summary"] = build_summary(result)
    return result


def build_summary(data: Dict[str, Any]) -> Dict[str, Any]:
    def items(path: str) -> List[Any]:
        payload = data.get(path, {})
        if isinstance(payload, dict) and isinstance(payload.get("items"), list):
            return payload["items"]
        if isinstance(payload, dict) and isinstance(payload.get("data"), list):
            return payload["data"]
        return []

    squad_rest = items("players_detailed_rest")
    squad_gsp = items("squad_gsp")
    schedule = items("club_schedule_gsp")

    unavailable = []
    for player in squad_rest + squad_gsp:
        if not isinstance(player, dict):
            continue
        if player.get("injured") or player.get("banned") or player.get("red_cards"):
            unavailable.append({
                "player_id": player.get("player_id"),
                "name": player.get("name") or player.get("player_name"),
                "injured": player.get("injured"),
                "banned": player.get("banned"),
                "red_cards": player.get("red_cards"),
                "yellow_cards": player.get("yellow_cards"),
            })

    by_position: Dict[str, int] = {}
    for player in squad_rest + squad_gsp:
        if not isinstance(player, dict):
            continue
        pos = str(player.get("positions") or player.get("position") or "unknown")
        by_position[pos] = by_position.get(pos, 0) + 1

    return {
        "club_id": data.get("metadata", {}).get("club_id"),
        "selected_season_id": data.get("metadata", {}).get("selected_season_id"),
        "detected_league_ids": data.get("metadata", {}).get("detected_league_ids", []),
        "squad_rest_count": len(squad_rest),
        "squad_gsp_count": len(squad_gsp),
        "schedule_fixture_count": len(schedule),
        "players_by_position_raw": by_position,
        "unavailable_or_warned_players": unavailable,
        "has_tactics": bool(data.get("club_tactics_gsp", {}).get("data")),
        "has_next_fixture": bool(data.get("next_fixture_gsp", {}).get("data")),
        "has_last_fixture": bool(data.get("last_fixture_gsp", {}).get("data")),
    }


def main(argv: Optional[Iterable[str]] = None) -> int:
    parser = argparse.ArgumentParser(description="Exporta información de un club de Soccerverse a JSON unificado.")
    parser.add_argument("--club-id", type=int, default=9401, help="ID del club en Soccerverse. Por defecto: 9401")
    parser.add_argument("--output", default=None, help="Ruta del JSON de salida. Por defecto: soccerverse_club_<club_id>.json")
    parser.add_argument("--include-mcp-analysis", action="store_true", help="Incluye llamadas opcionales al servidor MCP público.")
    parser.add_argument("--max-pages", type=int, default=20, help="Máximo de páginas por endpoint paginado.")
    parser.add_argument("--pretty", action="store_true", help="Genera JSON indentado. Por defecto también se indenta para legibilidad.")
    args = parser.parse_args(list(argv) if argv is not None else None)

    output = args.output or f"soccerverse_club_{args.club_id}.json"
    data = export_club(args.club_id, include_mcp_analysis=args.include_mcp_analysis, max_pages=args.max_pages)

    with open(output, "w", encoding="utf-8") as file:
        json.dump(data, file, ensure_ascii=False, indent=2)

    print(f"JSON generado: {output}")
    print(json.dumps(data.get("analysis_ready_summary", {}), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
