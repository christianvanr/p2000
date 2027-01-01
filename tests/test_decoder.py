import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from decoder import Decoder

D = Decoder()


def flex(codes, tekst, vlag="K", tijd="2026-12-31 19:13:50"):
    return D.regel(f"FLEX|{tijd}|1600/2/{vlag}/A|03.068|{codes}|ALN|{tekst}\n")


class Test(unittest.TestCase):
    def test_brandweer(self):
        b = flex("002029583 000108999 000202999 000204909", "P 2 BNH-10 BR afval De Weel Hoorn NH 105232")
        self.assertEqual((b.prio, b.dienst, b.plaats, b.voertuigen), ("P2", "Brandweer", "Hoorn NH", ["10-5232"]))
        self.assertEqual(b.capcodes[0].soort, "groep")
        self.assertIn(("BR", "brand"), b.termen)

    def test_ambulance_afkorting(self):
        b = flex("002029578 001520026 001520999", "A2 DP5 Westland Galgepad NAALDW VWS 15126")
        self.assertEqual((b.prio, b.dienst, b.regio, b.plaats, b.voertuigen),
                         ("A2", "Ambulance", "Haaglanden", "Naaldwijk", ["15-126"]))

    def test_groepsadres_telt_niet_als_dienst(self):
        b = flex("002029569 000120341 000120999", "A2 13341 Rokin 1012 Amsterdam 337")
        self.assertEqual((b.dienst, b.voertuigen), ("Ambulance", ["13-341"]))
        self.assertEqual(b.capcodes[0].soort, "groep")

    def test_rit_is_geen_voertuig(self):
        b = flex("001220499", "A1 10115 Rit 19932 Brink De Koog")
        self.assertEqual((b.rit, b.voertuigen, b.plaats), ("19932", ["10-115"], "De Koog"))

    def test_regio(self):
        self.assertEqual(flex("000126999 000220115", "A1 10115 Rit 199320 Brink De Koog").regio,
                         "Noord-Holland Noord")
        b = flex("000723141", "A1 Zeewolde 215857")
        self.assertEqual((b.regio, b.regio_geschat), ("Flevoland", True))
        b = flex("001180000", "TESTOPROEP MOB")
        self.assertEqual((b.regio, b.dienst), ("", ""))

    def test_geen_prio(self):
        self.assertEqual(flex("001180000", "TESTOPROEP MOB").prio, "")
        self.assertEqual(flex("001180000", "A12 afgesloten").prio, "")

    def test_fragmenten(self):
        self.assertIsNone(flex("000401021", "P 1 BR won", "F"))
        self.assertEqual(flex("000401021", "ing Assen", "C").tekst, "P 1 BR woning Assen")

    def test_pijp_in_tekst(self):
        self.assertEqual(flex("001180000", "a|b").tekst, "a|b")

    def test_utc_naar_lokaal(self):
        self.assertEqual(flex("001180000", "x").tijd.utctimetuple().tm_hour, 19)

    def test_rommel(self):
        for r in ("", "Enabled demodulators: FLEX", "FLEX|x", "FLEX|x|1/2/K/A|0|1|ALN|t",
                  "FLEX|2026-12-31 19:13:50|1/2/K/A|0|abc|ALN|t"):
            self.assertIsNone(D.regel(r))


if __name__ == "__main__":
    unittest.main()
