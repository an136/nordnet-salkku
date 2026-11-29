# Kehitysohjeet

Ohjelmaa ei enää kehitetä, eikä tähän repoon oteta muutoksia (pull requesteja).
Nämä ohjeet ovat omaa kopiota (fork) kehittävälle. Periaatteet, joiden
varassa ohjelma on rakennettu:

1. **Luvut ennen ulkoasua.** Tämä on rahaohjelma: hiljaa väärä luku on pahin
   mahdollinen vika. Jokainen laskentakorjaus saa testin, ja testin on
   kaaduttava ilman korjausta (kokeile palauttamalla vika hetkeksi).
2. **Sama kysymys, sama vastaus.** KPI-kortit, Tuottojaksot-taulukko ja
   Kehitys-kaavio laskevat samoja asioita eri koodipolkuja pitkin.
   `tests/test_consistency.py` lukitsee niiden yhtäpitävyyden — laajenna sitä,
   jos lisäät uuden näkymän samaan lukuun.
3. **Ei arvattuja tunnuksia.** ISIN → Yahoo-vastaavuus varmistetaan
   kauppahintoja vasten ennen kuin se hyväksytään (`salkku/autoticker.py`).
4. **Laskenta erillään käyttöliittymästä.** `engine`, `performance` ja `series`
   eivät tunne Qt:ta, jotta ne voi testata ilman ikkunaa.
5. **Menetelmävalinnat näkyviin.** Jos muutat jotain, joka vaikuttaa lukuihin
   (FIFO, ajoitus, kynnykset), päivitä moduulin docstring ja README.

## Kehitysympäristö

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m ruff check .
python -m pytest
```

GitHub Actions ajaa saman (ruff ja pytest) Python 3.11:llä ja 3.13:lla.

Testit käyttävät keksittyä esimerkkisalkkua (`salkku/sample.py`). Jos sinulla
on oma Nordnet-vienti, aja sama sarja myös sitä vasten asettamalla
`SALKKU_DATA_DIR` omaan datakansioosi — se löytää usein reunatapauksia, joita
esimerkissä ei ole.

Ohjelma on kehitetty Windows 11:llä, jolla Qt käyttää `windows11`-tyyliä.
Testit ajetaan ilman näkyvää ikkunaa (`QT_QPA_PLATFORM=offscreen`, myös
GitHub Actionsissa), joten ne varmistavat toiminnan mutta eivät ulkoasua.
Jos muutos koskee ulkoasua (korostukset, viivat, värit), katso se oikeassa
ikkunassa. Muilla alustoilla ulkoasu voi poiketa.

## Älä lisää omaa dataa

Tapahtumavienneissä on kaikki kauppasi, saldosi ja salkkusi numero. `data/` ja
juuren `*.csv` on jätetty versionhallinnan ulkopuolelle; älä ohita tätä
`git add -f`:llä. Jos tarvitset testiin vientirivejä, keksi ne (ks.
`tests/fakes.py`:n `tx()`-apuri ja `salkku/sample.py`).
