"""Sector rows for the Sector Rotation strip: core list unchanged, extra sectors display only."""
from src.feeds.nse_broad_market_feed import NSEBroadMarketFeed


def test_sector_rows_sorted_and_missing_skipped():
    idx_map = {
        "NIFTY BANK": {"last": "100", "percentChange": "0.5"},
        "NIFTY IT": {"last": 200, "percentChange": -2.1},
        "NIFTY AUTO": {"last": None, "percentChange": "bad"},
    }
    rows = NSEBroadMarketFeed._sector_rows(idx_map, ["NIFTY IT", "NIFTY BANK", "NIFTY AUTO", "NIFTY METAL"])
    assert [r["name"] for r in rows] == ["BANK", "IT"]
    assert rows[0] == {"name": "BANK", "full_name": "NIFTY BANK", "last": 100.0, "change_pct": 0.5}


def test_display_only_sectors_use_short_labels():
    idx_map = {"NIFTY PSU BANK": {"last": 7000, "percentChange": 1.234},
               "NIFTY OIL & GAS": {"last": 11000, "percentChange": -0.4}}
    labels = NSEBroadMarketFeed.DISPLAY_ONLY_SECTORS
    rows = NSEBroadMarketFeed._sector_rows(idx_map, list(labels.keys()), labels=labels)
    assert [(r["name"], r["change_pct"]) for r in rows] == [("PSU BANK", 1.23), ("OIL & GAS", -0.4)]
