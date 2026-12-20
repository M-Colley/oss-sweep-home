"""Continuous volunteering controls for the desktop client."""

import tkinter as tk
from tkinter import messagebox, ttk

from . import profile
from .local import LocalProvider
from .resources import Gates
from .session import Limits, Session, state_root
from .trial import run_trial
from .worker import Worker

_FIELDS = [
    ("url", "Coordinator", "", ""),
    ("invite", "Invitation", "", "secret"),
    ("repo", "Repository", "", ""),
    ("key", "OpenAI API key", "", "secret"),
]
_LIMITS = [
    ("package", "Tokens / task", "6000"),
    ("daily", "Tokens / day", "12000"),
    ("jobs", "Tasks / day", "3"),
    ("idle_minutes", "Idle minutes", "5"),
    ("max_cpu_percent", "CPU limit (%)", "60"),
    ("min_free_mb", "Free MiB", "1024"),
]


def create_worker(settings, invite, *, key="", local=True, root=None):
    if not local and settings["autostart"]:
        raise ValueError("Automatic login requires a local model.")
    gates = Gates(
        idle_minutes=settings["idle_minutes"],
        ac_only=settings["ac_only"],
        max_cpu_percent=settings["max_cpu_percent"],
        min_free_mb=settings["min_free_mb"],
    )
    limits = Limits(settings["daily"], settings["package"], settings["jobs"])
    session = Session(
        settings["url"],
        invite,
        settings["repo"],
        key,
        limits,
        root,
        provider=LocalProvider() if local else None,
    )
    return Worker(session, gates)


class VolunteerPanel:
    def simulation(self):
        def work():
            run_trial()
            self.events.put(("note", "Queue trial passed. One proposal reached independent review."))
            self.events.put(
                (
                    "meter",
                    "Empty queue   ›   Assignment   ›   Proposal   ›   Daily stop. No model or internet used.",
                )
            )

        self.run(work, "LOCAL TRIAL")

    def volunteer(self):
        if not self.page(
            4,
            "Volunteer in the background",
            "Enter a team invitation and one repository. Home waits for work while the app stays open.",
        ):
            return
        saved = tk.Frame(self.body, bg=self.body["bg"])
        saved.pack(fill="x", pady=(0, 8))
        for label, fn in [
            ("Run local trial", self.simulation),
            ("Use saved setup", self.restore_profile),
            ("Forget setup", self.forget_profile),
        ]:
            button = self.button(saved, label, fn, False)
            button.pack(side="left", padx=(0, 6))
            self.extra_controls.append(button)
        self.model_choice()
        self.fields([(label, default, mode) for _, label, default, mode in _FIELDS])
        self.label(
            self.body,
            "Daily limits reset at midnight UTC. Enter 0 to disable an idle, CPU or memory check.",
            9,
        ).pack(fill="x", pady=(10, 5))
        limits = tk.Frame(self.body, bg="white", padx=12, pady=8)
        limits.pack(fill="x")
        for col in range(3):
            limits.columnconfigure(col, weight=1, uniform="limits")
        for i, (_, label, default) in enumerate(_LIMITS):
            row, col = divmod(i, 3)
            self.label(limits, label, 9, bold=True).grid(row=row * 2, column=col, sticky="w", padx=4)
            field = ttk.Entry(limits, width=9, font=(self.font, 10))
            field.insert(0, default)
            field.grid(row=row * 2 + 1, column=col, sticky="ew", padx=4, pady=(2, 6), ipady=3)
            self.entries[label] = field
        checks = tk.Frame(self.body, bg=self.body["bg"])
        checks.pack(fill="x", pady=(6, 2))
        self.flags = {}
        self.profile_checks = []
        for key, label in (
            ("ac_only", "AC power only"),
            ("remember", "Save local setup"),
            ("autostart", "Resume at sign-in"),
        ):
            var = tk.BooleanVar(value=False)
            self.flags[key] = var
            button = ttk.Checkbutton(checks, text=label, variable=var, command=self.checks_changed)
            button.pack(side="left", padx=(0, 16))
            self.extra_controls.append(button)
            if key != "ac_only":
                self.profile_checks.append(button)
        self.provider_changed()
        self.label(
            self.body,
            "Checks apply before each task. Stop after task ends this run. Forget setup removes login restart.",
            9,
        ).pack(fill="x")
        self.actions("Review and start", self.start_worker, True)
        self.activity = ttk.Progressbar(self.body, length=250, maximum=100)
        self.activity.pack(fill="x", pady=6)
        self.note.configure(text="Try the local trial without an invitation or a model.")
        self.show_daily()

    def show_daily(self):
        from .ledger import Ledger

        try:
            path = state_root() / "budget.sqlite3"
            if path.exists():
                day = Ledger(path).today()
                self.meter.configure(
                    text=f"Today    {day.attempts} attempts    |    {day.tokens:,} tokens including {day.holds} holds"
                )
        except Exception:
            self.note.configure(text="Check your local budget storage before starting.")

    def checks_changed(self):
        local = self.model.get() == "local"
        if not local:
            self.flags["remember"].set(False)
        remember = self.flags["remember"].get()
        if not remember:
            self.flags["autostart"].set(False)
        self.profile_checks[0].configure(state="normal" if local else "disabled")
        self.profile_checks[1].configure(state="normal" if remember else "disabled")

    def forget_profile(self):
        if not messagebox.askokcancel(
            "Remove saved setup?",
            "Remove the saved invitation and sign-in restart from this account? Usage records and pending proposals stay on disk.",
        ):
            return
        try:
            profile.forget(state_root())
            self.flags["remember"].set(False)
            self.checks_changed()
            self.note.configure(text="Removed saved setup and sign-in restart.")
        except Exception:
            self.note.configure(
                text="Unable to remove the complete setup. Check your system credential store and startup settings."
            )

    def restore_profile(self, *, automatic=False):
        try:
            settings, invite = profile.load(state_root())
            if automatic and not settings["autostart"]:
                self.note.configure(text="Sign-in restart is disabled.")
                return
            self.model.set("local")
            self.provider_changed()
            for key, label, *_ in _FIELDS + _LIMITS:
                entry = self.entries[label]
                entry.delete(0, "end")
                if key in settings:
                    entry.insert(0, str(settings[key]))
            self.flags["ac_only"].set(settings["ac_only"])
            self.flags["remember"].set(True)
            self.flags["autostart"].set(settings["autostart"])
            self.checks_changed()
            # The saved key is never put into the editable invitation box.
            self.begin(settings, invite, local=True, automatic=automatic)
        except ValueError as exc:
            self.note.configure(text=str(exc)[:210])
        except Exception:
            self.note.configure(
                text="Could not load the saved local setup. Check the system credential store."
            )
        if not self.busy:
            self.root.after_idle(lambda: self.canvas.yview_moveto(1))

    def start_worker(self):
        try:
            values = {k: self.entries[label].get().strip() for k, label, *_ in _FIELDS}
            for key, label, _ in _LIMITS:
                value = self.entries[label].get().strip()
                if not value.isascii() or not value.isdecimal() or len(value) > 7:
                    raise ValueError(f"{label} needs a nonnegative whole number.")
                values[key] = int(value)
            invite, key = values.pop("invite"), values.pop("key")
            values.update(ac_only=self.flags["ac_only"].get(), autostart=self.flags["autostart"].get())
            self.begin(
                values,
                invite,
                key=key,
                local=self.model.get() == "local",
                save=self.flags["remember"].get(),
            )
        except ValueError as exc:
            self.note.configure(text=str(exc)[:210])
        except Exception:
            self.note.configure(
                text="Cannot open the local ledger or save this profile. No worker started."
            )

    def begin(self, settings, invite, *, key="", local, automatic=False, save=False):
        worker = create_worker(settings, invite, key=key, local=local)
        s = worker.session
        day = s.ledger.today()
        if not automatic:
            privacy = (
                "Your local model receives the source."
                if local
                else "OpenAI receives source for counting and generation. API charges apply. The key stays in memory."
            )
            persistence = ""
            if save:
                persistence = "\nSave the invitation in your system credential store."
                if settings["autostart"]:
                    persistence += " Start this local worker every time you sign in."
            elif (state_root() / profile.PROFILE_FILE).exists():
                persistence = "\nAn existing saved profile and its login settings stay unchanged."
            if not messagebox.askokcancel(
                "Authorize continuous work?",
                f"{s.repo} at {s.team.url}\n\nUp to {s.limits.jobs} attempts and {s.limits.daily:,} tokens per UTC day. "
                f"Maximum {s.limits.session:,} per task. Already used or held today: {day.tokens:,}.\n"
                "Allowances renew daily while running. The coordinator receives each proposal.\n\n"
                f"{privacy}{persistence}\n\nStart volunteering?",
            ):
                return
        if save:
            if not local:
                raise ValueError("Only local model setups can be saved.")
            profile.save(state_root(), settings, invite, autostart=settings["autostart"])
        for name in ("Invitation", "OpenAI API key"):
            self.entries[name].delete(0, "end")

        def meter(day, sent):
            self.events.put(
                (
                    "meter",
                    f"Today    {day.attempts} / {s.limits.jobs} tasks    |    {day.tokens:,} / {s.limits.daily:,} tokens    |    {day.holds} holds    |    {sent} sent this run",
                )
            )
            self.events.put(("progress", min(100, 100 * day.tokens / s.limits.daily)))

        def update(status, day, sent):
            delay = "" if status.state == "limit" else f" Next check in {status.seconds}s."
            self.events.put(("note", status.message + delay))
            meter(day, sent)

        def work():
            try:
                worker.run(self.stop, log, update)
            finally:
                meter(s.ledger.today(), worker.delivered)

        def log(message):
            self.events.put(("note", message))

        self.run(work, "LOCAL VOLUNTEER" if local else "API VOLUNTEER")
