"""
Crestora Breadth - which stocks are in the Nifty 50 and the Sensex, with their weights.

config/index_lists.json holds the date and official source of each list. The stocks, weights and broker codes are in
config/nifty50_scrip_map.json and config/sensex30_scrip_map.json. Weights drift daily and the exchanges change the
lists twice a year, so the page shows the date and says when the lists are old (a new file comes out every month).
"""

from __future__ import annotations

import datetime
import json
from pathlib import Path
from typing import Any, Dict, List, Optional

CONFIG = Path(__file__).resolve().parent.parent.parent / "config"
MAX_AGE_DAYS = 45
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))


def _load(name: str) -> Dict[str, Any]:
    try:
        return json.loads((CONFIG / name).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


_INFO = _load("index_lists.json")
_TOP: Dict[str, List[str]] = {}


def _key(index_name: str) -> str:
    """The app calls the indices NIFTY, NIFTY 50, SENSEX or SENSEX 30."""
    return "SENSEX" if "SENSEX" in index_name.upper() else "NIFTY"


def top_five(index_name: str) -> List[str]:
    """The five largest stocks by weight, taken from the list itself."""
    key = _key(index_name)
    if key not in _TOP:
        stocks = _load("nifty50_scrip_map.json" if key == "NIFTY" else "sensex30_scrip_map.json")
        _TOP[key] = sorted(stocks, key=lambda s: -float(stocks[s]["weight"]))[:5]
    return _TOP[key]


def list_info(index_name: str, today: Optional[datetime.date] = None) -> Dict[str, Any]:
    """Date, source and age of an index list. No readable date counts as old."""
    x = _INFO.get(_key(index_name)) or {}
    today = today or datetime.datetime.now(IST).date()
    try:
        age: Optional[int] = (today - datetime.date.fromisoformat(x["weights_as_of"])).days
    except (KeyError, ValueError):
        age = None
    return {"weights_as_of": x.get("weights_as_of"), "list_checked_on": x.get("list_checked_on"),
            "source": x.get("source"), "weights_note": x.get("weights_note"), "age_days": age,
            "is_old": age is None or age > MAX_AGE_DAYS}
