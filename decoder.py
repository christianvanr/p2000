"""Decodeert multimon-ng FLEX-regels naar leesbare P2000-meldingen."""
import csv
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

DATA = Path(__file__).resolve().parent / "data"

# Nummering van de veiligheidsregio's; voertuignummers beginnen hiermee.
REGIOS = dict(enumerate((
    "Groningen", "Friesland", "Drenthe", "IJsselland", "Twente",
    "Noord- en Oost-Gelderland", "Gelderland Midden", "Gelderland Zuid", "Utrecht",
    "Noord-Holland Noord", "Zaanstreek-Waterland", "Kennemerland",
    "Amsterdam-Amstelland", "Gooi en Vechtstreek", "Haaglanden", "Hollands Midden",
    "Rotterdam-Rijnmond", "Zuid-Holland Zuid", "Zeeland", "Midden- en West-Brabant",
    "Brabant Noord", "Brabant Zuid-Oost", "Limburg Noord", "Limburg Zuid",
    "Flevoland"), 1))

PRIO_UITLEG = {
    "A0": "Ambulance, hoogste spoed", "A1": "Ambulance, spoed",
    "A2": "Ambulance, minder spoed", "B1": "Ambulance, gepland vervoer",
    "B2": "Ambulance, gepland vervoer", "B": "Ambulance, gepland vervoer",
    "P0": "Hoogste spoed", "P1": "Spoed", "P2": "Minder spoed",
    "P3": "Geen spoed", "P4": "Geen spoed", "P5": "Geen spoed",
}

TERMEN = [(re.compile(p), uitleg) for p, uitleg in (
    (r"\bBR\b", "brand"),
    (r"\bB[A-Z]{2}-\d{2}\b", "gespreksgroep (radiokanaal) voor dit incident"),
    (r"\bOMS\b", "automatische melding via het openbaar meldsysteem"),
    (r"\bPAC\b", "melding via een particuliere alarmcentrale"),
    (r"\bVWS\b", "voorwaardenscheppend: ambulance strategisch verplaatst"),
    (r"\bDP\s?\d+\b", "standplaats voor dynamische paraatheid"),
    (r"\b(?:DIA|dia|Directe inzet)\b", "directe inzet ambulance"),
    (r"\bHV\b", "hulpverlening"),
    (r"\bOVD(?:-[A-Z]+)?\b", "officier van dienst"),
    (r"\bTS\b", "tankautospuit"),
    (r"\bHW\b", "hoogwerker"),
    (r"\bMMT\b|\b[Ll]ifeliner\b", "mobiel medisch team (traumahelikopter)"),
    (r"\bGRIP\s?\d?\b", "opgeschaalde regionale crisisorganisatie"),
    (r"\bAss\.", "assistentie"),
    (r"\bAmbu\b", "ambulance"),
    (r"\bLetsel\b", "ongeval met gewonden"),
)]

# Dorpsnamen die ook gewone woorden zijn.
GEEN_PLAATS = {"Een", "EEN"}

PRIO_RE = re.compile(r"^\W*(?:(A[012]|B[12]?)(?=\s|$)|(?:P|PRIO|Prio|prio)\s?([0-5])\b)")
RIT_RE = re.compile(r"\b(?:rit(?:nummer|nr)?|bon)\b\.?\s*:?\s*(\d{3,})", re.I)
GETAL_RE = re.compile(r"(?<![\d-])\d{5,6}(?![\d-])")


@dataclass
class Capcode:
    code: str
    dienst: str = ""
    regio: str = ""
    plaats: str = ""
    naam: str = ""
    soort: str = "onbekend"  # bekend | schatting | groep | onbekend


@dataclass
class Bericht:
    tijd: datetime
    tekst: str
    capcodes: list = field(default_factory=list)
    prio: str = ""
    dienst: str = ""
    regio: str = ""
    regio_geschat: bool = False
    dienst_geschat: bool = False
    plaats: str = ""
    rit: str = ""
    voertuigen: list = field(default_factory=list)
    termen: list = field(default_factory=list)
    raw: str = ""

    @property
    def spoed(self):
        return self.prio in ("A0", "A1", "P0", "P1")

    @property
    def zoektekst(self):
        return " ".join([self.tekst, self.prio, self.dienst, self.regio, self.plaats]
                        + [f"{c.code} {c.naam} {c.plaats}" for c in self.capcodes]).lower()


def _meeste(waarden):
    waarden = [w for w in waarden if w]
    return Counter(waarden).most_common(1)[0][0] if waarden else ""


class Decoder:
    def __init__(self, data=DATA):
        self.capcodes, self.plaatsen = {}, {}
        groepen, plaatsregio = defaultdict(list), defaultdict(Counter)
        with open(Path(data) / "capcodes.csv", encoding="utf-8", newline="") as f:
            for rij in csv.reader(f, delimiter=";"):
                if len(rij) < 5:
                    continue
                code, dienst, regio, plaats, naam = (x.strip() for x in rij[:5])
                self.capcodes[code] = (dienst, regio, plaats, naam)
                groepen[code[:4]].append((dienst, regio))
                plaatsregio[plaats][regio] += 1
        # Alleen plaatsen die vrijwel altijd bij dezelfde regio staan.
        self.plaatsregio = {p: t.most_common(1)[0][0] for p, t in plaatsregio.items()
                            if p and t.most_common(1)[0][1] / t.total() >= .8}
        # Een onbekende code krijgt alleen een schatting als de buren het eens zijn.
        self.buren = {}
        for prefix, leden in groepen.items():
            schatting = []
            for kolom in zip(*leden):
                waarde, n = Counter(kolom).most_common(1)[0]
                schatting.append(waarde if len(leden) >= 5 and n / len(leden) >= .8 else "")
            self.buren[prefix] = tuple(schatting)
        with open(Path(data) / "plaatsen.csv", encoding="utf-8") as f:
            for regel in f:
                afk, _, naam = regel.strip().partition(",")
                if naam and naam not in GEEN_PLAATS:
                    self.plaatsen[naam] = naam
                    if len(afk) >= 4:
                        self.plaatsen.setdefault(afk, naam)
        self.fragmenten = {}

    def capcode(self, code):
        kort = code[-7:]
        # Eerst de groepsadressen: de lijst noemt er twee ten onrechte Brandweer.
        if 2029568 <= int(code) <= 2029583:
            return Capcode(code, naam="Tijdelijk groepsadres (FLEX)", soort="groep")
        if kort in self.capcodes:
            return Capcode(code, *self.capcodes[kort], "bekend")
        dienst, regio = self.buren.get(kort[:4], ("", ""))
        return Capcode(code, dienst, regio,
                       soort="schatting" if dienst or regio else "onbekend")

    def vind_plaats(self, tekst):
        """De plaats staat achteraan: neem de laatste treffer, en daarvan de langste."""
        woorden = [w.strip(".,:;()[]") for w in tekst.split()]
        for eind in range(len(woorden), 0, -1):
            for begin in range(max(0, eind - 5), eind):
                naam = self.plaatsen.get(" ".join(woorden[begin:eind]))
                if naam:
                    return naam
        return ""

    def regel(self, regel):
        """Geeft een Bericht terug, of None als de regel er (nog) geen is."""
        regel = regel.strip()
        delen = regel.split("|", 6)
        if len(delen) != 7 or delen[0] != "FLEX":
            return None
        _, tijd, modus, _, codes, soort, tekst = delen
        codes = codes.split()
        if not codes or not all(c.isdigit() for c in codes):
            return None
        if soort not in ("ALN", "NUM", "SEC"):
            return None
        try:
            moment = datetime.strptime(tijd, "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
        except ValueError:
            return None
        # Lange berichten komen in stukken: F = begin/vervolg, C = laatste deel.
        velden = modus.split("/")
        vlag = velden[2] if len(velden) > 2 else "K"
        sleutel = tuple(codes)
        self.fragmenten = {k: v for k, v in self.fragmenten.items()
                           if abs((moment - v[0]).total_seconds()) < 120}
        if vlag == "F":
            oud = self.fragmenten.get(sleutel, (moment, ""))[1]
            self.fragmenten[sleutel] = (moment, oud + tekst)
            return None
        if vlag == "C":
            tekst = self.fragmenten.pop(sleutel, (moment, ""))[1] + tekst
        tekst = "".join(c if c.isprintable() else " " for c in tekst).strip()
        return self.ontleed(moment.astimezone(), codes, tekst, regel)

    def ontleed(self, tijd, codes, tekst, raw=""):
        b = Bericht(tijd, tekst, [self.capcode(c) for c in codes], raw=raw)
        m = PRIO_RE.match(tekst)
        if m:
            b.prio = m[1] or "P" + m[2]
        bekend = [c for c in b.capcodes if c.soort == "bekend"]
        # Testoproepen gebruiken losse codes; buren zeggen daar niets over.
        geschat = [c for c in b.capcodes if c.soort == "schatting"
                   and not tekst.upper().startswith("TEST")]

        b.dienst = _meeste(c.dienst for c in bekend)
        if not b.dienst and b.prio[:1] in ("A", "B"):
            b.dienst = "Ambulance"
        if not b.dienst:
            b.dienst = _meeste(c.dienst for c in geschat)
            b.dienst_geschat = bool(b.dienst)

        rit = RIT_RE.search(tekst)
        b.rit = rit[1] if rit else ""
        lengte = {"Ambulance": 5, "Brandweer": 6}.get(b.dienst)
        for g in GETAL_RE.finditer(tekst):
            nr = g[0]
            if nr != b.rit and len(nr) == lengte and int(nr[:2]) in REGIOS:
                b.voertuigen.append(f"{nr[:2]}-{nr[2:]}")

        b.plaats = self.vind_plaats(tekst)
        # Monitorcodes lopen vaak mee vanuit een andere regio en tellen dus het laatst.
        regionaal = [c for c in bekend if c.regio != "Landelijk"]
        if b.voertuigen:
            b.regio = REGIOS[int(b.voertuigen[0][:2])]
        if not b.regio:
            b.regio = _meeste(c.regio for c in regionaal
                              if not c.naam.lower().startswith("monitor"))
        if not b.regio:
            b.regio = _meeste(c.regio for c in regionaal)
        if not b.regio:
            b.regio = self.plaatsregio.get(b.plaats) or _meeste(c.regio for c in geschat)
            b.regio_geschat = bool(b.regio)
        for patroon, uitleg in TERMEN:
            t = patroon.search(tekst)
            if t:
                b.termen.append((t[0], uitleg))
        return b
