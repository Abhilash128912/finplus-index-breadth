"""
FinPlus+ Native Desktop HUD Floater
===================================
Module: finplus_index_breadth.desktop_floater.finplus_floater
Author: FinPlus+ Enterprise Infrastructure
Standard: Always-On-Top, Draggable, Frameless, Zero Laptop Server Needed

Presents the core market decision indicators:
1. Overall Market Trend (Strong Uptrend / Choppy / Downtrend)
2. Equities Directive (Buy / Sit Cash / Short)
3. Options Directive (Buy Calls / Do Not Buy Options / Buy Puts)
4. All-NSE breadth & 3:10 PM BTST check
"""

import sys
import time
import threading
import tkinter as tk
from tkinter import ttk
import requests

CLOUD_API_URL = "http://127.0.0.1:8000"


class FinPlusFloater(tk.Tk):
    def __init__(self, api_url=CLOUD_API_URL):
        super().__init__()
        self.api_url = api_url.rstrip("/")
        
        # Frameless & Always On Top
        self.overrideredirect(True)
        self.attributes("-topmost", True)
        self.attributes("-alpha", 0.94)
        
        # Dimensions & Position (Top Right Corner)
        w, h = 360, 95
        sw = self.winfo_screenwidth()
        x = sw - w - 24
        y = 24
        self.geometry(f"{w}x{h}+{x}+{y}")
        self.configure(bg="#070b12")
        
        # Dragging Bindings
        self._offset_x = 0
        self._offset_y = 0
        self.bind("<Button-1>", self._start_drag)
        self.bind("<B1-Motion>", self._on_drag)
        self.bind("<Button-3>", self._show_context_menu)
        
        self._build_ui()
        
        # Start Background Poller
        self._running = True
        self._thread = threading.Thread(target=self._poll_loop, daemon=True)
        self._thread.start()

    def _start_drag(self, event):
        self._offset_x = event.x
        self._offset_y = event.y

    def _on_drag(self, event):
        x = self.winfo_pointerx() - self._offset_x
        y = self.winfo_pointery() - self._offset_y
        self.geometry(f"+{x}+{y}")

    def _show_context_menu(self, event):
        menu = tk.Menu(self, tearoff=0, bg="#1e293b", fg="#e2e8f0", activebackground="#334155")
        menu.add_command(label="Close Floater", command=self.destroy)
        menu.post(event.x_root, event.y_root)

    def _build_ui(self):
        self.border_frame = tk.Frame(self, bg="#1e293b", padx=1, pady=1)
        self.border_frame.pack(fill="both", expand=True)
        
        self.inner_frame = tk.Frame(self.border_frame, bg="#070b12", padx=8, pady=4)
        self.inner_frame.pack(fill="both", expand=True)

        # Top Bar: Brand & Clock
        top_bar = tk.Frame(self.inner_frame, bg="#070b12")
        top_bar.pack(fill="x")
        
        self.brand_lbl = tk.Label(top_bar, text="⨁ FinPlus+ Intraday HUD", font=("Segoe UI", 9, "bold"), fg="#10b981", bg="#070b12")
        self.brand_lbl.pack(side="left")
        
        self.clock_lbl = tk.Label(top_bar, text="NO DATA", font=("Consolas", 8), fg="#64748b", bg="#070b12")
        self.clock_lbl.pack(side="right")
        
        # Mid Bar: 3 Decision Cards (Trend, Equities, Options)
        mid_bar = tk.Frame(self.inner_frame, bg="#070b12")
        mid_bar.pack(fill="x", pady=3)
        
        # Card 1: Trend
        f_trend = tk.Frame(mid_bar, bg="#0f172a", padx=4, pady=2, highlightbackground="#1e293b", highlightthickness=1)
        f_trend.pack(side="left", fill="both", expand=True, padx=1)
        tk.Label(f_trend, text="TREND", font=("Segoe UI", 7, "bold"), fg="#64748b", bg="#0f172a").pack()
        self.trend_lbl = tk.Label(f_trend, text="NO DATA", font=("Consolas", 8, "bold"), fg="#94a3b8", bg="#0f172a")
        self.trend_lbl.pack()

        # Card 2: Equities
        f_eq = tk.Frame(mid_bar, bg="#0f172a", padx=4, pady=2, highlightbackground="#1e293b", highlightthickness=1)
        f_eq.pack(side="left", fill="both", expand=True, padx=1)
        tk.Label(f_eq, text="EQUITIES", font=("Segoe UI", 7, "bold"), fg="#64748b", bg="#0f172a").pack()
        self.eq_lbl = tk.Label(f_eq, text="NO DATA", font=("Consolas", 8, "bold"), fg="#94a3b8", bg="#0f172a")
        self.eq_lbl.pack()

        # Card 3: Options
        f_opt = tk.Frame(mid_bar, bg="#0f172a", padx=4, pady=2, highlightbackground="#1e293b", highlightthickness=1)
        f_opt.pack(side="left", fill="both", expand=True, padx=1)
        tk.Label(f_opt, text="OPTIONS", font=("Segoe UI", 7, "bold"), fg="#64748b", bg="#0f172a").pack()
        self.opt_lbl = tk.Label(f_opt, text="NO DATA", font=("Consolas", 8, "bold"), fg="#94a3b8", bg="#0f172a")
        self.opt_lbl.pack()
        
        # Bottom Bar: Breadth & BTST Status Pill
        self.footer_frame = tk.Frame(self.inner_frame, bg="#1e293b", padx=4, pady=2)
        self.footer_frame.pack(fill="x", pady=1)
        
        self.footer_lbl = tk.Label(
            self.footer_frame,
            text="NSE ADR: NO DATA • BTST: NO DATA",
            font=("Consolas", 8, "bold"),
            fg="#e2e8f0",
            bg="#1e293b"
        )
        self.footer_lbl.pack(fill="x")

    def _poll_loop(self):
        while self._running:
            data = None
            try:
                b_resp = requests.get(f"{self.api_url}/api/breadth", timeout=4)
                if b_resp.status_code == 200:
                    data = b_resp.json()
            except Exception:
                pass
            self.after(0, self._show, data)
            time.sleep(3)

    def _show(self, data):
        """No answer from the server, or a missing figure, is shown as NO DATA; nothing old stays on screen."""
        nd = "NO DATA"
        colour = lambda d: {"emerald": "#10b981", "rose": "#f43f5e", "amber": "#f59e0b"}.get(d.get("color"), "#94a3b8")
        regime = (data or {}).get("market_regime") or {}
        root = (data or {}).get("broad_market") or {}
        trend = regime.get("trend") or {}
        eq = regime.get("equities_directive") or {}
        opt = regime.get("options_directive") or {}
        btst = (data or {}).get("btst") or {}
        short = {"STRONG_UPTREND": "STRONG UP", "UPTREND": "UPTREND", "CHOPPY": "CHOPPY", "CHOPPY_DIVERGENT": "MIXED",
                 "DOWNTREND": "DOWNTREND", "STRONG_DOWNTREND": "STRONG DOWN"}
        label = short.get(trend.get("code")) or ("CLOSED" if trend.get("label") == "MARKET CLOSED" else nd)
        self.clock_lbl.config(text=f"Data {root['timestamp'][11:19]}" if root.get("timestamp") else nd)
        self.trend_lbl.config(text=label, fg=colour(trend))
        self.eq_lbl.config(text=eq.get("badge") or nd, fg=colour(eq))
        self.opt_lbl.config(text=opt.get("badge") or nd, fg=colour(opt))
        adr = (root.get("broad_market") or {}).get("advance_decline_ratio")
        state = nd if not btst.get("status") or btst.get("data_status") == "NO_DATA" else (
            "CALL QUALIFIED" if btst.get("is_qualified") else "HOLD CASH")
        text = "NO CONNECTION TO THE SERVER" if data is None else f"NSE ADR: {nd if adr is None else f'{adr} : 1'} • BTST: {state}"
        self.footer_lbl.config(text=text)


if __name__ == "__main__":
    url = sys.argv[1] if len(sys.argv) > 1 else CLOUD_API_URL
    app = FinPlusFloater(api_url=url)
    app.mainloop()
