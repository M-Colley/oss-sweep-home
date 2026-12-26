"""Volunteer controls. Tk widgets run only on the main thread."""

import json
import os
import tkinter as tk
from pathlib import Path
from queue import Empty, SimpleQueue
from threading import Event, Thread
from tkinter import filedialog, font, messagebox, ttk

from . import packages, protocol, verify
from .ledger import Ledger
from .local import LocalProvider
from .network import Provider
from .panel import VolunteerPanel
from .session import Limits, Session, state_root

NAVY = "#122f37"
INK = "#173942"
TEAL = "#00695d"
PALE = "#e6f4ee"
PAPER = "#f5f7f4"
WHITE = "#ffffff"
MUTE = "#47626a"


class Window(VolunteerPanel):
    def __init__(self, root):
        self.root = root
        root.title("OSS Sweep Home")
        root.configure(bg=PAPER)
        root.minsize(640, 520)
        system = root.tk.call("tk", "windowingsystem")
        self.mac = system == "aqua"
        self.font = (
            font.nametofont("TkDefaultFont").actual("family")
            if self.mac
            else ("Segoe UI" if system == "win32" else "DejaVu Sans")
        )
        if self.mac:
            root.createcommand("tk::mac::Quit", self.close)
            root.bind("<MouseWheel>", self.scroll)
        self.closing = False
        self.events = SimpleQueue()
        self.stop = Event()
        self.busy = False
        self.extra_controls = []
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
            ("Work package", self.package),
            ("Team queue", self.contribute),
            ("Verify", self.verification),
            ("Volunteer", self.volunteer),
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

    def scroll(self, event):
        if self.body.winfo_reqheight() > self.canvas.winfo_height():
            self.canvas.yview_scroll(-int(event.delta), "units")

    def label(self, p, text, size=10, color=INK, bold=False):
        return tk.Label(
            p,
            text=text,
            bg=p["bg"],
            fg=color,
            font=(self.font, size + 2 if self.mac else size, "bold" if bold else "normal"),
            justify="left",
            anchor="w",
            wraplength=585,
            bd=0,
        )

    def button(self, p, name, cmd, primary=True):
        if self.mac:
            return ttk.Button(p, text=name, command=cmd, default="active" if primary else "normal")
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
            if self.mac:
                b.configure(default="active" if index == i else "normal")
            else:
                b.configure(bg=PALE if index == i else WHITE, fg=TEAL if index == i else INK)
        for child in self.body.winfo_children():
            child.destroy()
        self.extra_controls = []
        self.active_index = index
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
            "This example uses a fixed edit. Open a downloaded package to use a local model or your own OpenAI API key.",
            10,
            MUTE,
        ).pack(fill="x", pady=14)
        buttons = tk.Frame(self.body, bg=PAPER)
        buttons.pack(fill="x")
        self.button(buttons, "Volunteer", self.volunteer).pack(side="left", padx=(0, 8))
        self.button(buttons, "Open a work package", self.package, False).pack(side="left")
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

                picker = ttk.Button(frame, text="Browse", command=browse)
                picker.grid(row=i, column=2, padx=6)
                self.extra_controls.append(picker)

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

    def model_choice(self):
        self.model = tk.StringVar(value="local")
        row = tk.Frame(self.body, bg=PAPER)
        row.pack(fill="x", pady=(0, 8))
        for value, text in (("local", "Local llama.cpp"), ("openai", "OpenAI API")):
            button = ttk.Radiobutton(
                row, variable=self.model, value=value, text=text, command=self.provider_changed
            )
            self.extra_controls.append(button)
            button.pack(side="left", padx=(0, 20))
        self.model_note = self.label(self.body, "", 9, MUTE)
        self.model_note.pack(fill="x", pady=(0, 7))

    def provider_changed(self):
        if self.active_index == 4:
            self.checks_changed()
        key = self.entries["OpenAI API key"]
        key.configure(state="normal")
        if self.model.get() == "local":
            key.delete(0, "end")
            key.configure(state="disabled")
            self.model_note.configure(
                text="Start llama-server at 127.0.0.1:8080. Source stays on this PC during inference."
            )
        else:
            self.model_note.configure(
                text="OpenAI receives source for counting and generation. GPT-5.4 mini API charges apply."
            )

    def package(self):
        if not self.page(
            1,
            "Run one downloaded package",
            "Choose a task JSON file. The proposed edit stays on this PC for you to inspect and return.",
        ):
            return
        self.model_choice()
        self.fields(
            [
                ("Work package", "", "file"),
                ("Consent URL", os.environ.get("OSS_SWEEP_HOME_CONSENT", ""), ""),
                ("OpenAI API key", "", "secret"),
                ("Package tokens", "6000", ""),
                ("Daily tokens (UTC)", "12000", ""),
            ]
        )
        self.provider_changed()
        self.label(
            self.body,
            "The limit covers input and up to 1,800 output tokens. Both limits must cover the reservation before generation.",
            10,
            MUTE,
        ).pack(fill="x", pady=8)
        self.actions("Review package and limits", self.start_package)

    def start_package(self):
        def value(name):
            return self.entries[name].get().strip()

        source = Path(value("Work package"))
        consent_url = value("Consent URL")
        local = self.model.get() == "local"
        try:
            if not source.is_file():
                raise ValueError("Select a task JSON file.")
            task = packages.load_package(source)
            if task != protocol.sample_task() and not consent_url:
                raise ValueError(
                    "Paste the maintainer’s GitHub issue comment URL. Home checks permission online."
                )
            if not all(
                value(k).isascii() and value(k).isdecimal() and len(value(k)) <= 7
                for k in ("Package tokens", "Daily tokens (UTC)")
            ):
                raise ValueError("Enter whole token limits.")
            limits = Limits(daily=int(value("Daily tokens (UTC)")), session=int(value("Package tokens")))
            provider = LocalProvider() if local else Provider(value("OpenAI API key"))
            ledger = Ledger(state_root() / "budget.sqlite3")
            used = ledger.usage("preview")[0]
        except ValueError as error:
            self.note.configure(text=str(error)[:160])
            return
        except Exception:
            self.note.configure(text="Cannot open this task or token ledger.")
            return
        dest = filedialog.asksaveasfilename(
            title="Save proposal as a new file", initialfile="result.json", defaultextension=".json"
        )
        if not dest:
            return
        if Path(dest).exists():
            self.note.configure(text="Choose a new file to preserve existing results.")
            return
        disclosure = (
            "The local model will receive the snapshot on this PC."
            if local
            else "OpenAI will receive the issue and source. API charges apply."
        )
        if task != protocol.sample_task():
            disclosure += (
                "\nHome contacts GitHub to verify permission before counting, generation and export. "
                "GitHub receives the repository name and comment ID."
            )
        if not messagebox.askokcancel(
            "Confirm work package",
            f"Repository: {task['repository']}\nCommit: {task['base_sha']}\nFiles: {len(task['files'])}    License: {task['license']}\nPackage maximum: {limits.session:,} tokens\nToday: {used:,} / {limits.daily:,} tokens\n\n{disclosure}\nThe result stays local. Run this package?",
        ):
            return
        self.entries["OpenAI API key"].delete(0, "end")

        def work():
            try:
                packages.run_package(
                    source,
                    Path(dest),
                    provider,
                    limits.session,
                    limits.daily,
                    log=lambda msg: self.events.put(("note", msg)),
                    expected_task_id=task["id"],
                    consent_url=consent_url,
                )
                self.events.put(
                    ("note", "Proposal saved. Check the diff and have a reviewer run the regression.")
                )
            finally:
                total = ledger.usage("preview")[0]
                self.events.put(
                    ("meter", f"Today including holds    {total:,} / {limits.daily:,} tokens")
                )

        self.run(work, "LOCAL MODEL" if local else "OPENAI API")

    def contribute(self):
        if not self.page(
            2,
            "Join a project queue",
            "Use a trusted invitation. Your coordinator receives each proposal for independent review.",
        ):
            return
        self.model_choice()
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
        self.provider_changed()
        self.label(
            self.body,
            "Use owner/repo. This PC requests one change at a time. Both limits include input and output.",
            9,
            MUTE,
        ).pack(fill="x", pady=(8, 0))
        self.actions("Start session", self.start, True)

    def start(self):
        values = [f.get().strip() for f in self.entries.values()]
        try:
            limits = Limits(*(int(v) for v in values[4:]))
            local = self.model.get() == "local"
            session = Session(*values[:4], limits, provider=LocalProvider() if local else None)
            daily, _ = session.ledger.usage(session.identifier)
        except ValueError as error:
            self.note.configure(
                text="Check numeric limits." if "invalid literal" in str(error) else str(error)
            )
            return
        except Exception:
            self.note.configure(text="Cannot open local budget storage.")
            return
        disclosure = (
            "Your local model receives the source."
            if local
            else "OpenAI receives source for counting and generation. API charges apply."
        )
        if not messagebox.askokcancel(
            "Confirm session",
            f"Project: {session.repo}\nCoordinator: {session.team.url}\nDaily use including reservations: {daily:,} / {limits.daily:,}\nSession limit: {limits.session:,} tokens, {limits.jobs} task(s).\n\n{disclosure} Send proposals to this coordinator?",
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

        self.run(work, "LOCAL MODEL" if local else "OPENAI API")

    @staticmethod
    def usage(session):
        d, s = session.ledger.usage(session.identifier)
        return f"Today {d:,}    |    Session {s:,} tokens"

    def verification(self):
        if not self.page(
            3,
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
        self.extra_controls.append(self.demo_button)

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
        self.root.after_idle(lambda: self.canvas.yview_moveto(1))
        self.go.configure(state="disabled")
        self.note.configure(text="Starting…")
        self.meter.configure(text="")
        self.cancel.configure(state="normal", text="Stop after task")
        for control in self.nav + self.extra_controls + list(self.entries.values()):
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
                self.root.after(350 if self.active_index == 4 else 100, self.refresh)
                break
            if name == "progress":
                self.activity.configure(value=value)
                continue
            if name == "done":
                self.busy = False
                if self.closing:
                    self.root.destroy()
                    return
                self.status.configure(text="STOPPED" if self.stop.is_set() else "ENDED")
                self.cancel.configure(state="disabled", text="Stop after task")
                for control in self.nav + self.extra_controls + list(self.entries.values()) + [self.go]:
                    control.configure(state="normal")
                if "OpenAI API key" in self.entries:
                    self.provider_changed()
                break
            getattr(self, name).configure(text=value)


def launch(smoke=False, *, resume=False):
    root = tk.Tk()
    if smoke:
        root.withdraw()
    window = Window(root)
    if smoke:
        for page in (
            window.package,
            window.contribute,
            window.volunteer,
            window.verification,
            window.example,
        ):
            page()
            root.update_idletasks()
        root.destroy()
    else:
        if resume:
            window.volunteer()
            root.after_idle(lambda: window.restore_profile(automatic=True))
        root.mainloop()
    return 0
