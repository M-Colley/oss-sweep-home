"""Volunteer controls. Tk widgets run only on the main thread."""

import json
import tkinter as tk
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from tkinter import filedialog, messagebox, ttk

from . import protocol, verify
from .session import Limits, Session

NAVY = "#122f37"
INK = "#173942"
TEAL = "#00695d"
PALE = "#e6f4ee"
PAPER = "#f5f7f4"
WHITE = "#ffffff"
MUTE = "#47626a"


class Window:
    def __init__(self, root):
        self.root = root
        root.title("OSS Sweep Home")
        root.configure(bg=PAPER)
        root.minsize(640, 520)
        self.font = "Segoe UI" if root.tk.call("tk", "windowingsystem") == "win32" else "DejaVu Sans"
        self.closing = False
        self.events = SimpleQueue()
        self.stop = Event()
        self.busy = False
        banner = tk.Frame(root, bg=NAVY, padx=22, pady=14)
        banner.pack(fill="x")
        icon = tk.Canvas(banner, bg=NAVY, width=44, height=38, highlightthickness=0)
        icon.pack(side="left", padx=(0, 10))
        icon.create_line(6, 23, 20, 8, 36, 23, 20, 30, 6, 23, fill="#94dfbe", width=2)
        for x, y in [(6, 23), (20, 8), (36, 23), (20, 30)]:
            icon.create_oval(x - 4, y - 4, x + 4, y + 4, fill="#c5f7d6", outline="")
        self.label(banner, "OSS Sweep Home", 16, WHITE, True).pack(side="left")
        self.status = self.label(banner, "OFFLINE", 9, "#baf3d4", True)
        self.status.pack(side="right")
        bar = tk.Frame(root, bg=WHITE, padx=15)
        bar.pack(fill="x")
        self.nav = []
        for name, method in [
            ("Try a fix", self.example),
            ("Contribute", self.contribute),
            ("Verify", self.verification),
        ]:
            b = self.button(bar, name, method, False)
            b.pack(side="left", padx=3, pady=6)
            self.nav.append(b)
        self.area = tk.Frame(root, bg=PAPER)
        self.area.pack(expand=True, fill="both")
        self.canvas = tk.Canvas(self.area, bg=PAPER, highlightthickness=0, width=724, height=527)
        scroll = ttk.Scrollbar(self.area, command=self.canvas.yview)
        scroll.pack(side="right", fill="y")
        self.canvas.pack(side="left", fill="both", expand=True)
        self.canvas.configure(yscrollcommand=scroll.set)
        self.body = tk.Frame(self.canvas, bg=PAPER, padx=23, pady=16)
        window = self.canvas.create_window(0, 0, anchor="nw", window=self.body)
        self.body.bind(
            "<Configure>", lambda _e: self.canvas.configure(scrollregion=self.canvas.bbox("all"))
        )
        self.canvas.bind("<Configure>", lambda e: self.canvas.itemconfigure(window, width=e.width))
        root.protocol("WM_DELETE_WINDOW", self.close)
        self.example()

    def label(self, p, text, size=10, color=INK, bold=False):
        return tk.Label(
            p,
            text=text,
            bg=p["bg"],
            fg=color,
            font=(self.font, size, "bold" if bold else "normal"),
            justify="left",
            anchor="w",
            wraplength=585,
            bd=0,
        )

    def button(self, p, name, cmd, primary=True):
        return tk.Button(
            p,
            text=name,
            command=cmd,
            relief="flat",
            borderwidth=0,
            padx=14,
            pady=8,
            bg=TEAL if primary else WHITE,
            fg=WHITE if primary else INK,
            activebackground=PALE,
            activeforeground=TEAL,
            cursor="hand2",
            font=(self.font, 10, "bold"),
        )

    def page(self, index, title, subtitle):
        if self.busy:
            return False
        for i, b in enumerate(self.nav):
            b.configure(bg=PALE if index == i else WHITE, fg=TEAL if index == i else INK)
        for child in self.body.winfo_children():
            child.destroy()
        self.canvas.yview_moveto(0)
        self.status.configure(text="OFFLINE" if index == 0 else "READY")
        self.label(self.body, title, 16, INK, True).pack(fill="x")
        self.label(self.body, subtitle, 10, MUTE).pack(fill="x", pady=(3, 13))
        return True

    def example(self):
        if not self.page(
            0,
            "Where did item 11 go?",
            "Try the built-in example. No internet, account or credits required.",
        ):
            return
        proposal = protocol.sample_result()["proposal"]
        card = tk.Frame(self.body, bg=WHITE, padx=18, pady=15)
        card.pack(fill="x")
        self.label(card, "01    ISSUE     /     pages.py", 9, TEAL, True).pack(fill="x")
        self.label(card, protocol.sample_task()["objective"], 11).pack(fill="x", pady=(4, 15))
        self.label(card, "02    PROPOSED CHANGE", 9, TEAL, True).pack(fill="x")
        for line in proposal["unified_diff"].splitlines()[-2:]:
            lab = self.label(card, line, 11, "#984129" if line.startswith("-") else TEAL)
            lab.configure(
                font=("Courier", 11, "bold"),
                bg="#fff0eb" if line.startswith("-") else PALE,
                pady=6,
                padx=6,
            )
            lab.pack(fill="x", pady=(5, 0))
        self.label(card, "03    INDEPENDENT CHECK", 9, TEAL, True).pack(fill="x", pady=(17, 4))
        self.label(
            card,
            "The old text matches. A reviewer should run the same test twice and confirm that the page count changes from 1 to 2.",
            10,
        ).pack(fill="x")
        self.label(
            self.body,
            "This example uses a fixed edit. Live contributions use a project invitation and your own OpenAI API key.",
            10,
            MUTE,
        ).pack(fill="x", pady=14)
        buttons = tk.Frame(self.body, bg=PAPER)
        buttons.pack(fill="x")
        self.button(buttons, "Set contribution limits", self.contribute).pack(side="left")
        self.button(buttons, "Test with Docker", self.verification, False).pack(side="left", padx=10)

    def fields(self, names):
        frame = tk.Frame(self.body, bg=WHITE, padx=14, pady=8)
        frame.pack(fill="x")
        frame.columnconfigure(1, weight=1)
        self.entries = {}
        for i, (name, default, mode) in enumerate(names):
            self.label(frame, name, 10, INK, True).grid(
                row=i, column=0, sticky="w", padx=(0, 15), pady=4
            )
            field = ttk.Entry(frame, show="*" if mode == "secret" else "", font=(self.font, 10))
            field.insert(0, default)
            field.grid(row=i, column=1, sticky="ew", ipady=3)
            self.entries[name] = field
            if mode == "file":

                def browse(f=field, label=name):
                    ext = "py" if label == "Regression" else "json"
                    path = filedialog.askopenfilename(
                        title="Select " + label, filetypes=[(ext.upper(), "*." + ext)]
                    )
                    if path:
                        f.delete(0, "end")
                        f.insert(0, path)

                ttk.Button(frame, text="Browse", command=browse).grid(row=i, column=2, padx=6)

    def actions(self, label, method, stop=False):
        self.actionbar = tk.Frame(self.body, bg=PAPER)
        self.actionbar.pack(fill="x", pady=(8, 6))
        self.go = self.button(self.actionbar, label, method)
        self.go.pack(side="left")
        self.cancel = self.button(self.actionbar, "Stop after task", self.pause, False)
        if stop:
            self.cancel.pack(side="left", padx=8)
        self.cancel.configure(state="disabled")
        self.note = self.label(self.body, "Waiting for your confirmation.", 10, TEAL, True)
        self.note.pack(fill="x", pady=(4, 3))
        self.meter = self.label(self.body, "", 10, MUTE)
        self.meter.pack(fill="x")

    def contribute(self):
        if not self.page(
            1,
            "Choose what to contribute",
            "Use a trusted project invitation. Your provider receives the issue and source. The coordinator receives your unverified proposal.",
        ):
            return
        self.fields(
            [
                ("Coordinator", "", ""),
                ("Invitation", "", "secret"),
                ("Repository", "", ""),
                ("OpenAI API key", "", "secret"),
                ("Daily tokens (UTC)", "12000", ""),
                ("Session tokens", "6000", ""),
                ("Maximum tasks", "1", ""),
            ]
        )
        self.label(
            self.body,
            "Use owner/repo. This PC requests one change at a time with GPT-5.4 mini. Keys are cleared on start. API charges apply.",
            9,
            MUTE,
        ).pack(fill="x", pady=(8, 0))
        self.actions("Start session", self.start, True)

    def start(self):
        values = [f.get().strip() for f in self.entries.values()]
        try:
            limits = Limits(*(int(v) for v in values[4:]))
            session = Session(*values[:4], limits)
            daily, _ = session.ledger.usage(session.identifier)
        except ValueError as error:
            self.note.configure(
                text="Check numeric limits." if "invalid literal" in str(error) else str(error)
            )
            return
        except Exception:
            self.note.configure(text="Cannot open local budget storage.")
            return
        if not messagebox.askokcancel(
            "Confirm paid session",
            f"Project: {session.repo}\nCoordinator: {session.team.url}\nDaily use including reservations: {daily:,} / {limits.daily:,}\nSession limit: {limits.session:,} tokens, {limits.jobs} task(s).\n\nOpenAI receives source for counting and generation. API charges apply. Send proposals to this coordinator?",
        ):
            return
        for name in ("Invitation", "OpenAI API key"):
            self.entries[name].delete(0, "end")

        def work():
            def log(msg):
                d, s = session.ledger.usage(session.identifier)
                self.events.put(
                    (
                        "meter",
                        f"Today {d:,} / {limits.daily:,}    |    Session {s:,} / {limits.session:,} tokens including holds",
                    )
                )
                self.events.put(("note", msg))

            sent = session.run(self.stop, log)
            if sent:
                self.events.put(
                    (
                        "meter",
                        f"{sent} proposal(s) sent for independent review.    " + self.usage(session),
                    )
                )

        self.run(work, "CONTRIBUTING")

    @staticmethod
    def usage(session):
        d, s = session.ledger.usage(session.identifier)
        return f"Today {d:,}    |    Session {s:,} tokens"

    def verification(self):
        if not self.page(
            2,
            "Run the regression twice",
            "Use a dedicated Docker machine. Read the test first. Each version runs in a fresh Linux container without network access.",
        ):
            return
        self.fields([("Task", "", "file"), ("Result", "", "file"), ("Regression", "", "file")])
        self.label(
            self.body,
            "Select task.json, result.json and your reviewer-written Python test. The test must print EXPECTED-FAIL and exit 1 before the edit, then print EXPECTED-PASS and exit 0.",
            10,
            INK,
        ).pack(fill="x", pady=12)
        self.label(
            self.body,
            "Requires the pinned Python image in VERIFY.md. Execute only after reviewing the code. Containers cannot guarantee isolation.",
            10,
            MUTE,
        ).pack(fill="x")
        self.actions("Verify and save report", self.check)

        self.demo_button = self.button(
            self.actionbar, "Test built-in example", lambda: self.check(demo=True), False
        )
        self.demo_button.pack(side="left", padx=8)

    def check(self, demo=False):
        if self.busy:
            return
        paths = [Path(e.get().strip()) for e in self.entries.values()]
        if not demo and (
            [p.suffix for p in paths] != [".json", ".json", ".py"] or not all(p.is_file() for p in paths)
        ):
            self.note.configure(text="Select all three input files first.")
            return
        name = filedialog.asksaveasfilename(
            title="New verification report", defaultextension=".json", initialfile="evidence.json"
        )
        if not name:
            return
        dest = Path(name)
        if dest.exists():
            self.note.configure(text="Choose a new report name to preserve existing files.")
            return
        if not messagebox.askokcancel(
            "Run project code?",
            "Run the selected snapshots and regression in local Docker? Use an isolated machine without secrets.",
        ):
            return

        def work():
            if demo:
                raw = [
                    protocol.encode(protocol.sample_task()),
                    protocol.encode(protocol.sample_result()),
                ]
                test = protocol.SAMPLE_REGRESSION
            else:
                raw = [verify._read(p, protocol.MAX_PACKET) for p in paths[:2]]
                test = verify._read(paths[2], 32768)
            evidence = verify.verify(
                *(json.loads(data, object_pairs_hook=verify._unique_object) for data in raw),
                test,
                inputs=raw,
            )
            with dest.open("x", encoding="utf-8") as stream:
                json.dump(evidence, stream, indent=2)
            self.events.put(
                (
                    "meter",
                    f"Before exit {evidence['before']['exit_code']}    |    After exit {evidence['after']['exit_code']}    |    {evidence['os']} / {evidence['architecture']}",
                )
            )
            self.events.put(
                (
                    "note",
                    "Regression reproduced and fixed. Review the report."
                    if evidence["verified"]
                    else "Evidence failed. Review the saved report.",
                )
            )

        self.run(work, "VERIFYING")

    def pause(self):
        self.stop.set()
        self.cancel.configure(state="disabled", text="Stopping…")

    def close(self):
        if self.busy:
            self.closing = True
            self.pause()
            self.status.configure(text="FINISHING TASK")
        else:
            self.root.destroy()

    def run(self, work, status):
        self.busy = True
        self.stop.clear()
        self.status.configure(text=status)
        self.go.configure(state="disabled")
        self.note.configure(text="Starting…")
        self.meter.configure(text="")
        self.cancel.configure(state="normal", text="Stop after task")
        for control in self.nav + list(self.entries.values()):
            control.configure(state="disabled")

        def execute():
            try:
                work()
            except ValueError as error:
                self.events.put(("note", str(error)[:210]))
            except Exception:
                self.events.put(
                    ("note", "Unable to finish. Check local storage or Docker. No automatic retry.")
                )
            finally:
                self.events.put(("done", None))

        Thread(target=execute, daemon=False).start()
        self.root.after(80, self.refresh)

    def refresh(self):
        while True:
            try:
                name, value = self.events.get_nowait()
            except Empty:
                self.root.after(100, self.refresh)
                break
            if name == "done":
                self.busy = False
                if self.closing:
                    self.root.destroy()
                    return
                self.status.configure(text="STOPPED" if self.stop.is_set() else "ENDED")
                self.cancel.configure(state="disabled", text="Stop after task")
                for control in self.nav + list(self.entries.values()) + [self.go]:
                    control.configure(state="normal")
                break
            getattr(self, name).configure(text=value)


def launch(smoke=False):
    root = tk.Tk()
    if smoke:
        root.withdraw()
    window = Window(root)
    if smoke:
        for page in (window.contribute, window.verification, window.example):
            page()
            root.update_idletasks()
        root.destroy()
    else:
        root.mainloop()
    return 0
