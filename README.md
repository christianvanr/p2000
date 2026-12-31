# P2000-monitor

Terminalmonitor voor P2000 in de stijl van k9s. Vereist `rtl_fm`, `multimon-ng` en Python 3.10+; geen extra pakketten.

    ./p2000.py                 # start zelf de ontvanger
    ./p2000.py -d 1 -g 40      # andere dongle of versterking
    ./p2000.sh | ./p2000.py    # of via een bestaande pijp

Druk op `?` voor alle toetsen. Berichten worden bewaard in `data/berichten.log`; met `--no-log` niet.

Tests: `python3 tests/test_decoder.py`

## Gegevens

- `data/capcodes.csv`: http://p2000.bommel.net/cap2csv.php
- `data/plaatsen.csv`: https://github.com/cyberjunky/RTL-SDR-P2000Receiver-HA (MIT)

## Licentie

De code valt onder de MIT-licentie, zie `LICENSE`. De bestanden in `data/` komen van derden en vallen daar niet onder; zie de bronnen hierboven.
