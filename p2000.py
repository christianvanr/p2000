#!/usr/bin/env python3
"""P2000-monitor in de terminal, in de stijl van k9s."""
import argparse
import curses
import locale
import os
import queue
import shlex
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections import Counter, deque
from datetime import datetime
from pathlib import Path

from decoder import PRIO_UITLEG, Decoder

HIER = Path(__file__).resolve().parent
LOGBESTAND = HIER / "data" / "berichten.log"
MAX_BERICHTEN = 5000
LOGO = [r" ___ ___ __   __   __  ", r"| _ \_  )  \ /  \ /  \ ",
        r"|  _// / () | () | () |", r"|_| /___\__/ \__/ \__/ "]
DIENSTEN = ["", "Brandweer", "Ambulance", "Politie", "Overig"]
VIEWS = {"berichten": "berichten", "b": "berichten", "regios": "regios", "r": "regios",
         "regio": "regios", "capcodes": "capcodes", "c": "capcodes", "log": "log",
         "l": "log", "help": "help", "h": "help"}
HELP = """Navigeren
  ↑ ↓ / j k        regel omhoog of omlaag
  PgUp PgDn        pagina omhoog of omlaag
  g / G            naar boven (volgt nieuwe berichten) / naar onder
  Enter            details, of berichten van deze regio/capcode
  Esc              terug, daarna filters wissen

Filteren
  /tekst           zoek in melding, plaats, regio, dienst en capcode
  /!tekst          verberg wat overeenkomt
  0 1 2 3 4        alles, brandweer, ambulance, politie, overig
  s                alleen spoed (A0, A1, P0, P1)

Weergaven
  :berichten (:b)  alle meldingen
  :regios (:r)     aantal meldingen per regio
  :capcodes (:c)   meest gealarmeerde capcodes
  :log (:l)        uitvoer van rtl_fm en multimon-ng

Overig
  Ctrl-R           ontvanger herstarten
  q / :q           afsluiten

Een ~ voor dienst of regio betekent: geschat (uit de plaats of naburige capcodes)."""


class Ontvanger:
    """Draait rtl_fm | multimon-ng en zet de uitvoer in een wachtrij."""

    def __init__(self, args):
        self.args, self.q = args, queue.Queue()
        self.status, self.log = "start", deque(maxlen=500)
        self.procs, self.stop, self.opnieuw = [], threading.Event(), threading.Event()
        self.draad = None

    def start(self, stdin=None):
        doel = (lambda: self._lees_stdin(stdin)) if stdin else self._lus
        self.draad = threading.Thread(target=doel, daemon=True)
        self.draad.start()

    def noteer(self, tekst):
        self.log.append(f"{datetime.now():%H:%M:%S}  {tekst}")

    def _lees_stdin(self, bron):
        self.status = "stdin"
        for regel in bron:
            self.q.put(regel)
        self.status = "invoer gestopt"
        self.noteer("Einde van de invoer")

    def _stderr(self, naam, pijp):
        for regel in pijp:
            if regel.strip():
                self.noteer(f"{naam}: {regel.strip()}")

    def _lus(self):
        a = self.args
        rtl = ["rtl_fm", "-d", str(a.device), "-f", a.freq, "-M", "fm", "-s", "22050",
               "-g", str(a.gain), "-p", str(a.ppm)]
        mm = ["multimon-ng", "-a", "FLEX", "-t", "raw", "/dev/stdin"]
        while not self.stop.is_set():
            self.opnieuw.clear()
            self.noteer("start: " + shlex.join(rtl) + " | " + shlex.join(mm))
            try:
                p1 = subprocess.Popen(rtl, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, start_new_session=True)
                self.procs = [p1]
                p2 = subprocess.Popen(mm, stdin=p1.stdout, stdout=subprocess.PIPE,
                                      stderr=subprocess.PIPE, start_new_session=True)
                self.procs = [p1, p2]
                p1.stdout.close()
                for naam, p in (("rtl_fm", p1), ("multimon-ng", p2)):
                    pijp = open(p.stderr.fileno(), encoding="utf-8", errors="replace", closefd=False)
                    threading.Thread(target=self._stderr, args=(naam, pijp), daemon=True).start()
                self.status = "actief"
                if self.stop.is_set():
                    self.beeindig()
                for regel in p2.stdout:
                    self.q.put(regel.decode("utf-8", "replace"))
            except OSError as e:
                self.noteer(f"Fout: {e}")
            self.beeindig()
            if self.stop.is_set():
                break
            if not self.opnieuw.is_set():
                self.status = "gestopt, nieuwe poging"
                self.noteer("Ontvanger gestopt; nieuwe poging over 5 seconden")
                self.opnieuw.wait(5)

    def beeindig(self):
        for p in self.procs:
            if p.poll() is None:
                p.terminate()
        for p in self.procs:
            try:
                p.wait(2)
            except subprocess.TimeoutExpired:
                p.kill()
                p.wait()

    def herstart(self):
        self.opnieuw.set()
        for p in self.procs:
            if p.poll() is None:
                p.terminate()

    def sluit(self):
        self.stop.set()
        self.opnieuw.set()
        self.beeindig()
        if self.procs and self.draad:
            self.draad.join(3)


class App:
    def __init__(self, scherm, args, ontvanger, decoder):
        self.s, self.args, self.o, self.d = scherm, args, ontvanger, decoder
        self.berichten = deque(maxlen=MAX_BERICHTEN)  # nieuwste eerst
        self.view, self.stapel = "berichten", []
        self.dienst, self.spoed, self.filter = 0, False, ""
        self.regio = self.capcode = self.keus = None
        self.pos = self.top = self.scroll = 0
        self.invoer, self.modus, self.melding = "", "", ""
        self.sinds_start, self.tijden = 0, deque()
        self.laatste = None
        self.logf = None
        self.kleuren()
        if args.log:
            self.laad_log()

    def kleuren(self):
        curses.start_color()
        curses.use_default_colors()
        veel = curses.COLORS >= 256
        kl = {"rand": (39, 6), "titel": (51, 6), "sleutel": (208, 3), "logo": (214, 3),
              "dim": (244, 7), "Brandweer": (203, 1), "Ambulance": (221, 3),
              "Politie": (75, 4), "Overig": (114, 2), "goed": (84, 2), "fout": (196, 1),
              "tekst": (252, 7)}
        self.k = {}
        for i, (naam, (c256, c8)) in enumerate(kl.items(), 1):
            curses.init_pair(i, c256 if veel else c8, -1)
            self.k[naam] = curses.color_pair(i)

    # ---- gegevens ----
    def laad_log(self):
        if LOGBESTAND.exists():
            with open(LOGBESTAND, encoding="utf-8", errors="replace") as f:
                for regel in deque(f, maxlen=MAX_BERICHTEN):
                    b = self.d.regel(regel)
                    if b:
                        self.berichten.appendleft(b)
        fd = os.open(LOGBESTAND, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
        self.logf = open(fd, "w", encoding="utf-8")

    def verwerk(self):
        nieuw = False
        # Begrensd, zodat een grote invoer het toetsenbord niet blokkeert.
        for _ in range(500):
            try:
                regel = self.o.q.get_nowait()
            except queue.Empty:
                break
            if not regel.startswith("FLEX|"):
                if regel.strip():
                    self.o.noteer("multimon-ng: " + regel.strip())
                continue
            if self.logf:
                self.logf.write(regel.rstrip("\n") + "\n")
                nieuw = True
            b = self.d.regel(regel)
            if b:
                self.berichten.appendleft(b)
                self.sinds_start += 1
                self.laatste = time.monotonic()
                self.tijden.append(self.laatste)
        if nieuw:
            self.logf.flush()
        while self.tijden and self.tijden[0] < time.monotonic() - 60:
            self.tijden.popleft()

    @staticmethod
    def groep(b):
        return b.dienst if b.dienst in DIENSTEN[1:4] else "Overig"

    def rijen(self):
        if self.view == "log":
            regels = list(self.o.log)[::-1]
            return [r for r in regels if self.past(r.lower())]
        if self.view == "regios":
            totaal, spoed, dienst = Counter(), Counter(), Counter()
            for b in self.berichten:
                r = b.regio or "Onbekend"
                totaal[r] += 1
                spoed[r] += b.spoed
                dienst[r, self.groep(b)] += 1
            return [(r, n, spoed[r], *(dienst[r, d] for d in DIENSTEN[1:]))
                    for r, n in totaal.most_common() if self.past(r.lower())]
        if self.view == "capcodes":
            telling, info = Counter(), {}
            for b in self.berichten:
                for c in b.capcodes:
                    if c.soort != "groep":
                        telling[c.code] += 1
                        info[c.code] = c
            return [(n, info[k]) for k, n in telling.most_common()
                    if self.past(f"{k} {info[k].naam} {info[k].plaats} {info[k].regio} {info[k].dienst}".lower())]
        return [b for b in self.berichten
                if (not self.dienst or self.groep(b) == DIENSTEN[self.dienst])
                and (not self.spoed or b.spoed)
                and (not self.regio or (b.regio or "Onbekend") == self.regio)
                and (not self.capcode or any(c.code == self.capcode for c in b.capcodes))
                and self.past(b.zoektekst)]

    def past(self, tekst):
        f = self.filter.lower()
        if f.startswith("!"):
            return len(f) == 1 or f[1:] not in tekst
        return f in tekst

    # ---- tekenen ----
    def zet(self, y, x, tekst, attr=0, breedte=None):
        h, w = self.s.getmaxyx()
        ruimte = w - x if breedte is None else min(breedte, w - x)
        if 0 <= y < h and ruimte > 0 and x >= 0:
            try:
                self.s.addnstr(y, x, tekst, ruimte, attr)
            except curses.error:
                pass  # curses klaagt altijd over de cel rechtsonder

    def kop(self, w):
        k = self.k
        if self.args.stdin:
            bron = "stdin"
        else:
            bron = f"{self.args.freq}  gain {self.args.gain}  dongle {self.args.device}"
        leeftijd = "nog niets" if self.laatste is None else f"{int(time.monotonic() - self.laatste)}s geleden"
        ok = self.o.status in ("actief", "stdin")
        for y, (naam, waarde, attr) in enumerate((
                ("Bron:", bron, k["tekst"]),
                ("Status:", self.o.status, k["goed"] if ok else k["fout"]),
                ("Laatste:", leeftijd, k["tekst"]),
                ("Tempo:", f"{len(self.tijden)}/min", k["tekst"]),
                ("Nieuw:", f"{self.sinds_start} sinds start", k["tekst"]))):
            self.zet(y, 1, naam, k["sleutel"])
            self.zet(y, 11, waarde, attr | curses.A_BOLD, 32)
        hints = [("<0>", "alles"), ("<1>", "brandweer"), ("<2>", "ambulance"),
                 ("<3>", "politie"), ("<4>", "overig"), ("<s>", "alleen spoed"),
                 ("</>", "filter"), ("<:>", "weergave"), ("<enter>", "details"),
                 ("<?>", "help"), ("<q>", "stop")]
        for i, (toets, wat) in enumerate(hints):
            kol, y = divmod(i, 5)
            x = 45 + kol * 23
            if x + 21 <= w:
                self.zet(y, x, toets, k["titel"] | curses.A_BOLD)
                self.zet(y, x + 9, wat, k["dim"])
        if w >= 140:
            for y, regel in enumerate(LOGO):
                self.zet(y, w - 25, regel, k["logo"] | curses.A_BOLD)

    def kader(self, y, h, w, titel):
        r = self.k["rand"]
        self.zet(y, 0, "┌" + "─" * (w - 2) + "┐", r)
        for i in range(y + 1, y + h - 1):
            self.zet(i, 0, "│", r)
            self.zet(i, w - 1, "│", r)
        self.zet(y + h - 1, 0, "└" + "─" * (w - 2) + "┘", r)
        titel = f" {titel} "[:max(0, w - 4)]
        self.zet(y, max(2, (w - len(titel)) // 2), titel, self.k["titel"] | curses.A_BOLD)

    def teken(self):
        self.s.erase()
        h, w = self.s.getmaxyx()
        if h < 12 or w < 50:
            self.zet(0, 0, "Venster te klein (minimaal 50x12)")
            self.s.refresh()
            return
        self.kop(w)
        y0, bh = 5, h - 6
        if self.modus:
            self.zet(5, 1, ("/" if self.modus == "filter" else ":") + self.invoer + "█",
                     self.k["titel"] | curses.A_BOLD)
            y0, bh = 6, h - 7
        self.pagina = max(1, bh - 3)
        if self.view in ("detail", "help"):
            self.teken_tekst(y0, bh, w)
        else:
            self.teken_tabel(y0, bh, w)
        kruimel = " > ".join([v for v, *_ in self.stapel] + [self.view])
        self.zet(h - 1, 1, f" {kruimel} ", self.k["sleutel"] | curses.A_REVERSE)
        self.zet(h - 1, len(kruimel) + 5, self.melding, self.k["sleutel"])
        self.s.refresh()

    def teken_tabel(self, y0, bh, w):
        rijen = self.rijen()
        n = len(rijen)
        # Volg bovenaan nieuwe berichten; blijf anders op het gekozen bericht staan.
        if self.view == "berichten" and self.keus is not None and self.pos > 0:
            self.pos = next((i for i, b in enumerate(rijen) if b is self.keus), self.pos)
        self.pos = max(0, min(self.pos, n - 1))
        self.keus = rijen[self.pos] if n else None
        self.top = max(0, min(self.top, self.pos, n - self.pagina))
        if self.pos >= self.top + self.pagina:
            self.top = self.pos - self.pagina + 1
        delen = [DIENSTEN[self.dienst] if self.view == "berichten" else "",
                 "spoed" if self.spoed and self.view == "berichten" else "",
                 (self.regio or "") if self.view == "berichten" else "",
                 (self.capcode or "") if self.view == "berichten" else ""]
        titel = f"{self.view}({', '.join(d for d in delen if d) or 'alles'})[{n}]"
        if self.filter:
            titel += f" </{self.filter}>"
        self.kader(y0, bh, w, titel)

        if self.view == "berichten":
            vandaag = datetime.now().date()
            smal = w < 100
            kol = [("TIJD", 12), ("PRIO", 5), ("DIENST", 11)]
            kol += [] if smal else [("REGIO", 21)]
            kol += [("PLAATS", 17), ("MELDING", w)]

            def cellen(b):
                t = b.tijd.strftime("%H:%M:%S" if b.tijd.date() == vandaag else "%d-%m %H:%M")
                c = [t, b.prio or "-", ("~" if b.dienst_geschat else "") + (b.dienst or "?")]
                c += [] if smal else [("~" if b.regio_geschat else "") + (b.regio or "?")]
                return c + [b.plaats or "-", b.tekst]

            def kleur(b):
                return self.k[self.groep(b)] | (curses.A_BOLD if b.spoed else 0)
        elif self.view == "regios":
            kol = [("REGIO", 28), ("TOTAAL", 8), ("SPOED", 8), ("BRANDW", 8), ("AMBU", 8),
                   ("POLITIE", 9), ("OVERIG", 8)]
            cellen, kleur = (lambda r: map(str, r)), (lambda r: self.k["tekst"])
        elif self.view == "capcodes":
            kol = [("AANTAL", 8), ("CAPCODE", 11), ("DIENST", 13), ("REGIO", 27),
                   ("PLAATS", 18), ("FUNCTIE", w)]

            def cellen(r):
                n, c = r
                t = "~" if c.soort == "schatting" else ""
                return [str(n), c.code, t + c.dienst if c.dienst else "?",
                        t + c.regio if c.regio else "?", c.plaats or "-", c.naam or "-"]

            def kleur(r):
                d = r[1].dienst
                return self.k[d if d in DIENSTEN[1:4] else "Overig"]
        else:
            kol = [("UITVOER", w)]
            cellen, kleur = (lambda r: [r]), (lambda r: self.k["tekst"])

        x = 2
        for naam, br in kol:
            self.zet(y0 + 1, x, naam, curses.A_BOLD, min(br - 1, w - 1 - x))
            x += br
        for i, rij in enumerate(rijen[self.top:self.top + self.pagina]):
            y, x, attr = y0 + 2 + i, 2, kleur(rij)
            if self.top + i == self.pos:
                attr |= curses.A_REVERSE
                self.zet(y, 1, " " * (w - 2), attr)
            for (_, br), cel in zip(kol, cellen(rij)):
                ruimte = min(br - 1, w - 1 - x)
                if len(cel) > ruimte > 1:
                    cel = cel[:ruimte - 1] + "…"
                self.zet(y, x, cel, attr, max(0, ruimte))
                x += br
        if not n:
            tekst = "Geen resultaten" if self.berichten else "Wachten op berichten…"
            self.zet(y0 + bh // 2, max(2, (w - len(tekst)) // 2), tekst, self.k["dim"])

    def detail(self, b, breed):
        k, uit = self.k, []

        def veld(naam, waarde, attr=None):
            delen = textwrap.wrap(waarde, max(10, breed - 15)) or ["-"]
            for i, deel in enumerate(delen):
                uit.append((f"{naam + ':' if not i else '':<14}", deel, attr or k["tekst"]))

        def kopje(t):
            uit.extend([("", "", 0), (t, "", 0)])
        schat = "  (geschat)"
        veld("Melding", b.tekst, k[self.groep(b)] | curses.A_BOLD)
        veld("Tijd", b.tijd.strftime("%d-%m-%Y %H:%M:%S"))
        veld("Prioriteit", f"{b.prio}  {PRIO_UITLEG.get(b.prio, '')}" if b.prio else "-",
             k["fout"] | curses.A_BOLD if b.spoed else None)
        veld("Dienst", (b.dienst or "Onbekend") + (schat if b.dienst_geschat else ""))
        veld("Regio", (b.regio or "Onbekend") + (schat if b.regio_geschat else ""))
        veld("Plaats", b.plaats or "-")
        veld("Voertuigen", ", ".join(b.voertuigen) or "-")
        veld("Ritnummer", b.rit or "-")
        if b.termen:
            kopje("Betekenis")
            for term, uitleg in b.termen:
                uit.append((f"  {term:<16}", uitleg, k["tekst"]))
        kopje(f"Gealarmeerd ({sum(c.soort != 'groep' for c in b.capcodes)})")
        for c in b.capcodes:
            if c.soort == "bekend":
                t = " · ".join(x for x in (c.dienst, c.regio, c.plaats, c.naam) if x)
            elif c.soort == "schatting":
                t = "~ " + " · ".join(x for x in (c.dienst, c.regio) if x) + " (geschat)"
            else:
                t = c.naam or "onbekend"
            uit.append((f"  {c.code}  ", t, k["tekst"] if c.soort == "bekend" else k["dim"]))
        kopje("Ruwe FLEX-regel")
        uit += [("  ", r, k["dim"]) for r in textwrap.wrap(b.raw, max(10, breed - 4))]
        return uit

    def teken_tekst(self, y0, bh, w):
        if self.view == "help":
            regels = [("", r, self.k["tekst"] if r.startswith(" ") else self.k["sleutel"])
                      for r in HELP.splitlines()]
        else:
            regels = self.detail(self.keus, w - 4)
        self.kader(y0, bh, w, "help" if self.view == "help" else
                   f"detail({self.keus.plaats or self.keus.dienst or 'bericht'})")
        zicht = bh - 2
        self.scroll = max(0, min(self.scroll, len(regels) - zicht))
        for i, (naam, tekst, attr) in enumerate(regels[self.scroll:self.scroll + zicht]):
            self.zet(y0 + 1 + i, 2, naam, self.k["sleutel"], w - 4)
            self.zet(y0 + 1 + i, 2 + len(naam), tekst, attr, max(0, w - 4 - len(naam)))

    # ---- toetsen ----
    def open(self, view):
        self.stapel.append((self.view, self.pos, self.top, self.filter, self.keus))
        self.view, self.scroll = view, 0
        if view != "detail":
            self.pos = self.top = 0
            self.filter = ""
            if view != "help":
                self.keus = None

    def terug(self):
        if self.stapel:
            if self.view == "berichten":
                self.regio = self.capcode = None
            self.view, self.pos, self.top, self.filter, self.keus = self.stapel.pop()
        else:
            self.filter, self.dienst, self.spoed = "", 0, False
            self.regio = self.capcode = None

    def naar(self, view):
        if view == "help":
            if self.view != "help":
                self.open("help")
            return
        self.stapel.clear()
        self.view, self.pos, self.top, self.filter, self.keus = view, 0, 0, "", None
        self.regio = self.capcode = None

    def typ(self, t):
        if t == "\x1b":
            if self.modus == "filter":
                self.filter = ""
            self.modus = ""
        elif t in ("\n", "\r", curses.KEY_ENTER):
            modus, self.modus = self.modus, ""
            if modus == "opdracht":
                opdracht = self.invoer.strip().lower()
                if opdracht in ("q", "quit", "stop"):
                    return False
                if opdracht in VIEWS:
                    self.naar(VIEWS[opdracht])
                elif opdracht:
                    self.melding = f"Onbekende weergave: {opdracht}"
        else:
            if t in (curses.KEY_BACKSPACE, "\x7f", "\b"):
                self.invoer = self.invoer[:-1]
            elif isinstance(t, str) and t.isprintable():
                self.invoer += t
            if self.modus == "filter":
                self.filter = self.invoer
        return True

    def toets(self, t):
        self.melding = ""
        if t == curses.KEY_RESIZE:
            return True
        if self.modus:
            return self.typ(t)
        tekstview = self.view in ("detail", "help")
        stap = {curses.KEY_UP: -1, "k": -1, curses.KEY_DOWN: 1, "j": 1,
                curses.KEY_PPAGE: -self.pagina, curses.KEY_NPAGE: self.pagina,
                "g": -10**6, curses.KEY_HOME: -10**6, "G": 10**6, curses.KEY_END: 10**6}.get(t)
        if stap is not None:
            if tekstview:
                self.scroll += stap
            else:
                self.pos, self.keus = max(0, self.pos + stap), None
        elif t == "q":
            return False
        elif t == "\x1b":
            self.terug()
        elif t == "?":
            self.naar("help")
        elif t == ":":
            self.modus, self.invoer = "opdracht", ""
        elif t == "\x12":
            if self.args.stdin:
                self.melding = "Herstarten kan niet bij invoer via stdin"
            else:
                self.o.herstart()
                self.melding = "Ontvanger wordt herstart"
        elif tekstview:
            pass
        elif t == "/":
            self.modus, self.invoer = "filter", self.filter
        elif t in ("\n", "\r", curses.KEY_ENTER) and self.keus is not None:
            if self.view == "berichten":
                self.open("detail")
            elif self.view in ("regios", "capcodes"):
                regio = self.keus[0] if self.view == "regios" else None
                code = self.keus[1].code if self.view == "capcodes" else None
                self.open("berichten")
                self.regio, self.capcode = regio, code
        elif self.view == "berichten" and t in ("0", "1", "2", "3", "4"):
            self.dienst, self.pos, self.keus = int(t), 0, None
        elif self.view == "berichten" and t == "s":
            self.spoed, self.pos, self.keus = not self.spoed, 0, None
        return True

    def lus(self):
        try:
            curses.curs_set(0)
        except curses.error:
            pass
        self.s.timeout(250)
        self.s.keypad(True)
        door = True
        while door:
            self.verwerk()
            self.teken()
            try:
                t = self.s.get_wch()
            except curses.error:
                continue
            door = self.toets(t)


def main():
    p = argparse.ArgumentParser(description="P2000-monitor in de terminal")
    p.add_argument("-f", "--freq", default="169.65M", help="frequentie (standaard %(default)s)")
    p.add_argument("-g", "--gain", default="30", help="versterking (standaard %(default)s)")
    p.add_argument("-d", "--device", default="0", help="nummer of serienummer van de dongle")
    p.add_argument("-p", "--ppm", type=int, default=0, help="frequentiecorrectie")
    p.add_argument("--no-log", dest="log", action="store_false",
                   help="berichten niet bewaren of teruglezen")
    args = p.parse_args()
    args.stdin = not sys.stdin.isatty()
    locale.setlocale(locale.LC_ALL, "")
    os.environ.setdefault("ESCDELAY", "25")
    bron = None
    if args.stdin:
        # Berichten via de pijp; het toetsenbord leest dan van /dev/tty.
        bron = open(os.dup(0), encoding="utf-8", errors="replace")
        try:
            tty = os.open("/dev/tty", os.O_RDONLY)
        except OSError:
            sys.exit("Geen terminal gevonden.")
        os.dup2(tty, 0)
        os.close(tty)
    decoder, ontvanger = Decoder(), Ontvanger(args)

    def einde(*_):
        raise KeyboardInterrupt
    signal.signal(signal.SIGTERM, einde)
    signal.signal(signal.SIGHUP, einde)

    def start(scherm):
        app = App(scherm, args, ontvanger, decoder)
        ontvanger.start(bron)
        app.lus()
    try:
        curses.wrapper(start)
    except KeyboardInterrupt:
        pass
    finally:
        ontvanger.sluit()


if __name__ == "__main__":
    main()
