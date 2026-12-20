"""Dialogs for updating the app and browsing/installing tested addons, plus the feedback links in the Help menu."""
import gui_platform
import os, subprocess, sys, tkinter as tk, webbrowser
from tkinter import ttk, messagebox

import gui_addons as ga
import gui_sources as gs
import gui_update as gu
from gui_common import BG

SITE = f"https://github.com/{ga.REPO}"
LINKS = {
    "Report a bug...": f"{SITE}/issues/new?template=bug_report.yml",
    "Suggest an idea...": f"{SITE}/issues/new?template=idea.yml",
    "Submit an addon for the catalog...": f"{SITE}/issues/new?template=addon_submission.yml",
    "Addon guide (write your own)...": f"{SITE}/blob/{ga.BRANCH}/docs/ADDONS.md",
    "Contributing...": f"{SITE}/blob/{ga.BRANCH}/CONTRIBUTING.md",
    "Project page on GitHub...": SITE,
}


class UpdateDialog(tk.Toplevel):
    def __init__(self, app, auto_check=True):
        super().__init__(app.root, bg=BG)
        self.app, self.info, self.addon_updates = app, None, []
        self.title("Check for updates")
        self.geometry("560x340")
        self.transient(app.root)
        self.head = tk.Label(self, bg=BG, font=(gui_platform.DIALOG_FONT_NAME, 10, "bold"), anchor="w", justify="left")
        self.head.pack(fill="x", padx=10, pady=(10, 2))
        tk.Label(self, bg=BG, fg="#555", anchor="w", justify="left", wraplength=530,
                 text="Updating keeps your settings, installed addons, logs and node memory. Every file that is replaced is backed up first, "
                      "and files you may have edited (emergency_agent.py) are kept.").pack(fill="x", padx=10)
        self.log = tk.Text(self, height=9, wrap="word", state="disabled", bg="white", relief="sunken", bd=2)
        self.log.pack(fill="both", expand=True, padx=10, pady=8)
        b = tk.Frame(self, bg=BG)
        b.pack(fill="x", padx=10, pady=(0, 10))
        self.btn_check = ttk.Button(b, text="Check again", command=self.check)
        self.btn_go = ttk.Button(b, text="Download && install".replace("&&", "&"), command=self.install, state="disabled")
        self.btn_restart = ttk.Button(b, text="Restart now", command=self.restart, state="disabled")
        for w in (self.btn_check, self.btn_go, self.btn_restart): w.pack(side="left", padx=3)
        ttk.Button(b, text="Close", command=self.destroy).pack(side="right")
        self.head.config(text=f"Installed version: {gui_platform.shown_version(gu.local_version())}")
        if auto_check: self.check()

    def say(self, text):
        self.log.config(state="normal")
        self.log.insert("end", text + "\n")
        self.log.see("end")
        self.log.config(state="disabled")

    def check(self):
        self.say("Checking GitHub for the newest version of mcIRC and of your addons...")
        self.btn_go.config(state="disabled")
        mgr = self.app.addons
        installed = {n: mgr.installed_version(n) for n in mgr.discover()}
        def work():
            info = gu.check()
            try: addons = ga.updates_available(installed, ga.fetch_catalog())
            except Exception as e: addons = e                        # the app check still counts when the catalog can't be read
            return info, addons
        def done(r):
            if isinstance(r, Exception): return self.say(f"Could not check: {r}")
            self.info, addons = r
            if isinstance(addons, Exception):
                self.say(f"(Could not read the addon catalog: {addons})")
                addons = []
            self.addon_updates = addons
            if hasattr(self.app, "note_updates"): self.app.note_updates(self.info["remote"] if self.info["newer"] else "", addons)
            parts = []
            if self.info["newer"]: parts.append(f"mcIRC {self.info['remote']}  (installed: {self.info['local']})")
            if addons: parts.append(f"{len(addons)} addon update{'s' if len(addons) > 1 else ''}")
            self.head.config(text=("Update available: " + " + ".join(parts)) if parts else f"You are up to date ({self.info['local']}, addons too).")
            self.say(f"Newest version on GitHub: {self.info['remote']}")
            for name, old, new, _ in addons: self.say(f"Addon '{name}': {old} -> {new}")
            if parts: self.btn_go.config(state="normal")
        self.app.bg(work, done)

    def install(self):
        app_newer = bool(self.info and self.info.get("newer"))
        what = "the newest mcIRC and your addons" if app_newer and self.addon_updates else "the newest mcIRC" if app_newer else "the newer addons"
        if not messagebox.askokcancel("Install update", f"Download and install {what} now?\nYour settings, addons, logs and node memory are kept.", parent=self):
            return
        self.btn_go.config(state="disabled")
        progress = lambda t: self.app.q.put(("call", lambda: self.say(t)))
        mgr, pending = self.app.addons, list(self.addon_updates)
        def work():
            res = gu.apply_update(progress=progress) if app_newer else None
            done_addons = list(mgr.update_installed()) if app_newer else []     # from the packages that came with the new version
            got = {n for n, _, _ in done_addons}
            for name, old, new, entry in pending:                                   # and anything newer in the catalog
                if name in got or ga.vkey(mgr.installed_version(name)) >= ga.vkey(new): continue
                progress(f"Updating addon '{name}'...")
                ga.install_from_catalog(entry)
                done_addons.append((name, old, new))
            return res, done_addons
        def done(r):
            if isinstance(r, Exception):
                self.say(f"Update failed - nothing was changed: {r}")
                self.btn_go.config(state="normal")
                return
            res, addons = r
            if res:
                self.say(f"Updated {gui_platform.shown_version(res['old'])} -> {gui_platform.shown_version(res['new'])}: {len(res['updated'])} file(s) replaced, {len(res['added'])} added.")
                for rel in res["kept"]: self.say(f"Kept your edited {rel}; the new version is saved as {rel}.new (copy your changes into it, or rename it to adopt).")
            for name, old, new in addons:
                if not res and name in mgr.loaded: mgr.reload(name)                 # addons only: they run the new version straight away
                self.say(f"Addon '{name}' updated {old} -> {new} (its settings are unchanged).")
            if res and res["updated"]: self.say(f"Backup of replaced files: {res['backup']}")
            if res:
                self.head.config(text=f"Updated to {gui_platform.shown_version(res['new'])} - restart to use it.")
                self.btn_restart.config(state="normal")
                self.done_box(f"mcIRC was updated to {gui_platform.shown_version(res['new'])}" + (f" ({len(addons)} addon(s) too)" if addons else "")
                              + ".\nIt runs the new version after a restart.", restart=True)
            else:
                self.head.config(text="Addons updated - they are running the new version already.")
                self.done_box(f"{len(addons)} addon(s) updated - they are running the new version already.", restart=False)
            self.addon_updates = []
            if hasattr(self.app, "show_update_flag"): self.app.show_update_flag()      # installed: the UPDATE square goes away
        self.app.bg(work, done)

    def done_box(self, text, restart):
        """'Update done' with a 'Restart mcIRC' tick box (ticked when mcIRC itself was updated): OK restarts it when ticked."""
        box = tk.Toplevel(self, bg=BG)
        box.title("Update done")
        box.transient(self)
        box.resizable(False, False)
        tk.Label(box, text=text, bg=BG, justify="left", wraplength=360).pack(anchor="w", padx=14, pady=(14, 8))
        box.restart = tk.BooleanVar(value=restart)
        tk.Checkbutton(box, text="Restart mcIRC", variable=box.restart, bg=BG).pack(anchor="w", padx=10)
        def ok():
            again = box.restart.get()
            box.destroy()
            if again: self.restart()
        box.ok = ok
        ttk.Button(box, text="OK", command=ok).pack(pady=(8, 12))
        box.protocol("WM_DELETE_WINDOW", box.destroy)              # closing it with X: no restart
        box.bind("<Return>", lambda e: ok())
        self.last_done_box = box
        return box

    def restart(self):
        """Starts a new mcIRC that waits for this one to close (the radio and the one-copy lock are free by then) and connects again if this
        one was connected, then closes this one."""
        args = restart_args(sys.argv, os.getpid(), getattr(self.app, "connected", False))
        subprocess.Popen([sys.executable] + args, cwd=ga.BASE_DIR)
        self.app.quit()


def restart_args(argv, pid, connected):
    """The command line of the restarted mcIRC: the same, plus --wait-pid <this process> (and --connect when it was connected)."""
    out, skip = [], False
    for a in argv:
        if skip: skip = False; continue
        if a == "--wait-pid": skip = True; continue
        if a == "--connect": continue
        out.append(a)
    return out + ["--wait-pid", str(pid)] + (["--connect"] if connected else [])


class CatalogDialog(tk.Toplevel):
    """Tested community addons, straight from the project's addons-catalog.json."""
    def __init__(self, app):
        super().__init__(app.root, bg=BG)
        self.app, self.entries = app, {}
        self.title("Browse addons")
        self.geometry("760x380")
        self.transient(app.root)
        cols = ("title", "version", "author", "state", "description")
        self.t = ttk.Treeview(self, columns=cols, show="headings", selectmode="browse")
        for c, w in zip(cols, (150, 60, 90, 90, 330)):
            self.t.heading(c, text=c.capitalize())
            self.t.column(c, width=w, anchor="w")
        self.t.pack(fill="both", expand=True, padx=6, pady=6)
        self.note = tk.Label(self, bg=BG, fg="#555", anchor="w", justify="left", wraplength=730,
                             text="Only addons that were reviewed and tested by the maintainers are listed. An addon runs with full access to your PC - "
                                  "install ones you trust. Want yours listed? See Help > Submit an addon.")
        self.note.pack(fill="x", padx=6)
        b = tk.Frame(self, bg=BG)
        b.pack(fill="x", padx=6, pady=6)
        ttk.Button(b, text="Install / update", command=self.install).pack(side="left", padx=2)
        ttk.Button(b, text="Refresh", command=self.load).pack(side="left", padx=2)
        ttk.Button(b, text="Close", command=self.destroy).pack(side="right")
        self.load()

    def load(self):
        self.note.config(text=self.note.cget("text"))
        def done(r):
            if isinstance(r, Exception):
                messagebox.showerror("Browse addons", f"Could not load the catalog:\n{r}", parent=self)
                return
            self.t.delete(*self.t.get_children())
            have = ga.read_installed()
            self.entries = {e["name"]: e for e in r}
            for e in r:
                cur = have.get(e["name"])
                state = "not installed" if not cur else "installed" if ga.vkey(cur["version"]) >= ga.vkey(e["version"]) else f"update ({cur['version']})"
                author = e.get("author", "") + (f" (github.com/{e['repo']})" if e.get("repo") else "")
                self.t.insert("", "end", iid=e["name"], values=(e["title"], e["version"], author, state, e.get("description", "")))
            follow = [e for e in r if gs.watched(e)]
            if follow: self.app.bg(lambda: {e["name"]: gs.upstream_note(e) for e in follow}, notes_done)
        def notes_done(notes):                              # newer upstream versions the maintainers haven't reviewed yet
            if isinstance(notes, Exception) or not self.winfo_exists(): return
            for name, note in notes.items():
                if note and self.t.exists(name):
                    vals = list(self.t.item(name, "values"))
                    vals[3] = f"{vals[3]} - {note}"
                    self.t.item(name, values=vals)
        self.app.bg(ga.fetch_catalog, done)

    def install(self):
        sel = self.t.selection()
        if not sel: return
        e = self.entries[sel[0]]
        if not messagebox.askokcancel("Install addon", f"Install '{e['title']}' {e['version']} by {e.get('author', '?')}?\n\nAddons run code with full access to your PC.", parent=self):
            return
        def done(r):
            if isinstance(r, Exception): return messagebox.showerror("Install addon", f"Install failed:\n{r}", parent=self)
            self.app.addons.set_enabled(r["name"], True)
            installed_box(self.app, self, r)            # (offers to install the Python packages it needs)
            self.load()
        self.app.bg(lambda: ga.install_from_catalog(e), done)


def installed_box(app, parent, info, title="Install addon"):
    """After an addon is installed: says so, and when it needs Python packages this PC lacks, offers to install them now (pip, in the
    background) instead of only telling the person to run pip themselves.  On success the addon is loaded again so it uses them."""
    msg = f"'{info['title']}' {info['version']} installed and switched on."
    missing = info.get("missing") or []
    if not missing: return messagebox.showinfo(title, msg, parent=parent)
    names = " ".join(missing)
    if not messagebox.askyesno(title, f"{msg}\n\nIt needs extra Python packages that aren't on this PC: {names}\n\nInstall them now? mcIRC runs pip "
                               "for its own Python; it can take a minute. (No: you can run  pip install " + names + "  yourself later.)", parent=parent):
        return
    app.status_line(f"*** Installing {names} for '{info['title']}' (pip) - this can take a minute...", "info")
    def done(r):
        if isinstance(r, Exception): still, said = missing, str(r)
        else: still, said = r
        if still:
            app.status_line(f"*** Couldn't install {' '.join(still)} for '{info['title']}'.", "warn")
            tail = "\n".join(said.strip().splitlines()[-8:])
            return messagebox.showerror(title, f"Couldn't install: {' '.join(still)}\n\n{tail}\n\nYou can try yourself:  pip install {' '.join(still)}", parent=parent)
        if info["name"] in app.addons.loaded: app.addons.reload(info["name"])      # it now finds what it needs
        app.status_line(f"*** Installed {names} - '{info['title']}' is ready.", "info")
        messagebox.showinfo(title, f"Installed {names}. '{info['title']}' is ready.", parent=parent)
    app.bg(lambda: ga.pip_install(missing), done)


def open_link(label): webbrowser.open(LINKS[label])
