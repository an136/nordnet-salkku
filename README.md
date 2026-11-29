# Nordnet-salkku

Sijoitussalkun seurantaohjelma. Lukee Nordnetin tapahtumaviennin, rakentaa
siitä salkun tilanteen ja historian, hakee päätöskurssit ja päivänsisäiset
kurssit Yahoo Financesta (Helsingin, Tukholman ja Kööpenhaminan osakkeiden
päätöskurssit pörssistä eli Nasdaq Nordicista, rahastojen tuoreimman arvon
suoraan Nordnetista) ja
näyttää kaiken yhdessä näkymässä. Avoinna oleva ikkuna päivittää kurssit
itse 15 minuutin välein (ks. [*Kurssien haku*](#kurssien-haku)). Myös kryptovaluutat (esim.
Yahoon `BTC-EUR`) toimivat: ne arvostetaan ympäri vuorokauden, ja muualla
ostetut kryptot voi lisätä omina kirjauksina (ks. [*Kryptot omina
kirjauksina*](#kryptot-omina-kirjauksina)).

> **In English:** Nordnet-salkku is a desktop portfolio tracker (Python, PySide6) for
> the Finnish Nordnet transaction export. It rebuilds positions, FIFO cost
> basis, cash and credit from the raw export, fetches closing prices from
> Yahoo Finance and shows time-weighted returns (with and without leverage),
> XIRR, dividends and benchmark comparisons. Cryptocurrencies (Yahoo tickers
> such as `BTC-EUR`) are supported too; crypto bought elsewhere can be added
> as manual entries — an AI assistant can read a crypto exchange's export and
> turn it into those entries. The user interface and the
> documentation are in Finnish. Try it with the bundled fictional sample
> portfolio — see [*Kokeilu esimerkkisalkulla*](#kokeilu-esimerkkisalkulla) below.

**En kehitä ohjelmaa enää.** Ota oma kopio (fork) ja kehitä sitä vapaasti —
MIT-lisenssi sallii sen. Kommentit ohjelmasta ovat silti tervetulleita
sähköpostiin: in755@proton.me.

**Ota käyttöön ja muokkaa omaksesi.** Ohjelma on rakennettu yhden salkun
Nordnet-tapahtumien varassa, joten se tuntee vain osan Nordnetin
tapahtumatyypeistä — kaikkia mahdollisia tapahtumia ei ole ollut tiedossa.
Voit ottaa ohjelman vapaasti käyttöön ja saada omat tapahtumavientisi
luettua oikein esimerkiksi tekoälyavusteisella kehityksellä: ohjelma listaa
tunnistamattomat vientirivit Tiedot-välilehdellä (ks. [*Tunnistamattomat
vientirivit*](#tunnistamattomat-vientirivit)), ja niiden pohjalta tunnistuksen voi lisätä.

> **I no longer develop this program.** Fork it and develop it freely — the
> MIT license allows that. Comments about the program are still welcome by
> email: in755@proton.me.
>
> **Use it and adapt it.** The program was built around one portfolio's
> Nordnet transactions, so it knows only some of Nordnet's transaction
> types — not every possible transaction has been seen. You are free to use
> it and to get your own exports read correctly, for example with AI-assisted
> development: the program lists unrecognized export rows on the Tiedot tab
> (see [*Tunnistamattomat vientirivit*](#tunnistamattomat-vientirivit)), and support for them can be added
> from there.

![Nordnet-salkku-ohjelman päänäkymä: tunnusluvut, omistukset, jakauma ja tuottokehitys vertailuindeksiin](docs/kuvakaappaus.png)

*Kuvassa on ohjelman mukana tuleva keksitty esimerkkisalkku (ks. [Kokeilu esimerkkisalkulla](#kokeilu-esimerkkisalkulla)).*

**Vastuuvapaus.** Ohjelma on harrasteprojekti, ei sijoitusneuvontaa eikä
veroilmoituksen pohja. Luvut voivat olla virheellisiä — tarkista olennaiset
luvut aina Nordnetista. Ks. [*Lisenssi*](#lisenssi).

## Käynnistys

Vaatii Pythonin 3.11 tai uudemman. Kehitetty ja testattu Windows 11:llä
(Python 3.13, PySide6 6.11). Muilla alustoilla (Windows 10, macOS, Linux)
ohjelma toimii, mutta Qt piirtää niillä käyttöliittymän eri tyylillä, joten
ulkoasu voi poiketa kuvakaappauksesta.

```bash
pip install -r requirements.txt
python main.py
```

Windowsissa voi myös kaksoisnapsauttaa `Salkku.bat`.

Käyttöliittymä on tehty PySide6:lla (Qt for Python). Qt:ta ei tarvitse
asentaa erikseen: `pip` tuo sen valmiiksi käännettynä PySide6-paketin
mukana. Paketti on iso — asennettuna noin 700 Mt. Ks. [*Riippuvuudet ja
lisenssit*](#riippuvuudet-ja-lisenssit).

Ensimmäisellä käynnistyksellä ohjelma ilmoittaa, ettei tapahtumavientiä vielä
ole: lataa vienti Nordnetista (tapahtumien vienti CSV-muodossa) ja tuo se
painikkeesta **Tuo vienti**. Kaikki oma data — viennit, asetukset, tunnuskartta, omat
kirjaukset ja kurssivälimuisti — tallentuu kansioon `data/`, joka on jätetty
versionhallinnan ulkopuolelle (ks. [*Oma data ja yksityisyys*](#oma-data-ja-yksityisyys)).

### Kokeilu esimerkkisalkulla

Ohjelman mukana tulee keksitty esimerkkisalkku (`salkku/sample.py`): noin
kolmen vuoden tapahtumat Nordnetin vientimuodossa ja synteettiset kurssit.
Kaikki luvut ovat keksittyjä.

```bash
python -m salkku.sample esimerkki
```

Windowsissa (PowerShell):

```powershell
$env:SALKKU_DATA_DIR = "esimerkki"; python main.py --offline
```

macOS/Linux:

```bash
SALKKU_DATA_DIR=esimerkki python main.py --offline
```

Esimerkkikansion asetuksissa verkkohaku on valmiiksi pois päältä
(`"offline": true`), koska esimerkki käyttää oikeita tickereitä keksityillä
kursseilla: Yahoon oikeat kurssit kirjoittuisivat keksittyjen päälle, eivätkä
ne täsmää keksittyihin kauppahintoihin. `--offline` on siis vain varmistus.
`SALKKU_DATA_DIR` vaihtaa datakansion, ja kaikki — myös viennit — luetaan
vain siitä, joten esimerkki ei sekoitu omaan dataan. Jos esimerkin luvut
joskus sotkeutuvat, poista kansio ja luo se uudelleen.

| Komento | Mitä tekee |
| --- | --- |
| `python main.py` | avaa käyttöliittymän |
| `python main.py --report` | tulostaa tilanteen tekstinä, ei ikkunaa |
| `python main.py --offline` | ei verkkohakua, käyttää vain välimuistia |
| `F5` ohjelmassa | pakottaa kurssien haun |
| `Ctrl+N` ohjelmassa | avaa omat tapahtumat |
| `Ctrl+I` ohjelmassa | tuo uusi tapahtumavienti |
| `Osingot`-painike | avaa osinkosivun koko näytölle |
| `Esc` osinkosivulla | palaa päänäkymään |

Testit ajetaan `python -m pytest` (vaatii `pip install -r
requirements-dev.txt`) — ks. [*Testit*](#testit) alempana.

## Uuden tapahtumaviennin tuonti

Painike **Tuo vienti** (`Ctrl+I`) → valitse Nordnetista ladattu `.csv`. Tiedosto
kopioidaan kansioon `data/import/` ja salkku lasketaan heti uudelleen.
Tiedosto luetaan ennen kopiointia: muu kuin Nordnetin tapahtumavienti
hylätään ilmoituksen kera. Kopio saa aina päätteen `.csv`, joten myös
esimerkiksi Excelistä Unicode-tekstinä (`.txt`) tallennettu vienti kelpaa.

Aiemmat viennit eivät katoa: **kaikki** kansion tiedostot luetaan ja
yhdistetään, ja päällekkäiset tapahtumat karsitaan Nordnetin pysyvän
tapahtumatunnuksen (`Id`) perusteella. Tämä on tärkeää, koska Nordnetin vienti
on usein aikarajattu — jos tiedosto vain korvattaisiin, vanha historia
menetettäisiin. Saman viennin voi siis tuoda vahingossa monta kertaa ilman
mitään vaikutusta lukuihin.

Kansiossa jo olevaa vientiä ei koskaan korvata. Nordnet nimeää jokaisen
viennin samoin (`transactions-and-notes-export.csv`), joten uusi vienti saa
tarvittaessa numeron perään (`…export_2.csv`, `…export_3.csv`). Täsmälleen
saman tiedoston uudelleentuonti ei tee kopiota.

Tiedot-välilehti listaa jokaisen viennin ja sen, montako riviä siitä oli uusia.
Vientien poistaminen tapahtuu poistamalla tiedosto kansiosta `data/import/`.
Tiedostot luetaan luonnollisessa nimijärjestyksessä (`vienti2` ennen
`vienti10`), joten ne voi nimetä vapaasti uudelleen.

Viennit luetaan **vain** tästä kansiosta; muualle (esim. ohjelmakansioon)
jätettyä tiedostoa ei huomioida. Tiedoston voi myös kopioida kansioon itse
ilman painiketta.

Jos vienti tuo mukanaan yhtiön tai rahaston, jota ohjelma ei tunne, sille
**etsitään hintalähde automaattisesti** (ks. [*Tunnuskartta*](#tunnuskartta)). Ohjelma kertoo
viestillä, jos tunnus löytyi. Jos ei löytynyt, **napsauta riviä
omistustaulukossa hiiren oikealla** ja valitse *Vaihda hintalähde* (tai
kaksoisnapsauta riviä ja paina omistusnäkymän *Vaihda hintalähde…*), ja anna
sen Yahoo-tunnus (esim. `NOKIA.HE`); kurssihistoria haetaan seuraavalla
latauksella.

## Salkun ylläpito vientien välissä

Nordnetin vienti on muuttumaton lähde, jota ohjelma ei koskaan kirjoita.
Uudet tapahtumat syötetään painikkeesta **Omat tapahtumat** (`Ctrl+N`):

| Laji | Syötettävät tiedot |
| --- | --- |
| Osto / Myynti | yhtiö, kpl, hinta/kpl, kulut |
| Osinko | yhtiö, bruttosumma, valinnaisesti osinkoon oikeutetut kpl |
| Ennakonpidätys | yhtiö, summa |
| Talletus / Nosto | summa |
| Luoton korko | summa |
| Palvelumaksu, ALV, Hyvitys | summa |

Kirjauksen päivä voi olla enintään tämä päivä: tulevaisuuteen päivätty
kirjaus (esim. vuosiluvun kirjoitusvirhe) siirtäisi koko salkun päivämäärän
eteenpäin ja vääristäisi jaksoluvut.

Kirjaukset tallentuvat tiedostoon `data/journal.json` ja yhdistetään vientiin
vasta laskennassa. Ostossa hankinta-arvoksi kirjautuu `kpl × hinta + kulut`,
myynnissä myyntituloksi `kpl × hinta − kulut`, ja realisoitunut tulos lasketaan
FIFO-periaatteella — täsmälleen kuten viennistä luetuilla riveillä.

Jos `journal.json`, `settings.json` tai `instruments.json` on rikki (esim.
käsin muokatessa jäänyt ylimääräinen pilkku), ohjelma ottaa alkuperäisen
talteen nimelle `<nimi>.rikki-<aika>.json` ja kertoo siitä ikkunalla. Rikkinäisen
`journal.json`:n päälle ei kirjoiteta lainkaan: uusia omia kirjauksia ei voi
tehdä ennen kuin tiedosto on korjattu.

Uudelle yhtiölle voi antaa lomakkeessa Yahoo-tunnuksen (esim. `SAMPO.HE`),
jolloin kurssihistoria haetaan automaattisesti seuraavalla latauksella. Ilman
tunnusta arvo pysyy viimeisimmässä omassa kauppahinnassa (rivi merkitään `≈`).

<a id="kryptot-omina-kirjauksina"></a>**Kryptot omina kirjauksina.** Muualla kuin Nordnetissa ostetut kryptot
lisätään ostoina ja myynteinä tällä lomakkeella, ja Yahoo-tunnukseksi
annetaan esim. `BTC-EUR` tai `ETH-EUR` (ks. [*Kryptovaluutat*](#kryptovaluutat)). Kryptopörssin
tapahtumaviennin voi lukea tekoälyavustajalla ja antaa sen lisätä kaupat
omiksi kirjauksiksi (`data/journal.json`). Tarkista lopputulos: kappaleet,
hinnat ja kulut euroina sekä päivät. Jos ostoihin käytetty raha ei tullut
Nordnet-tililtä, kirjaa sitä vastaava talletus, ettei salkun kassa mene
miinukselle (se näkyisi luottona).

**Kaksoiskirjaukset.** Kun viet Nordnetista uuden tiedoston, se sisältää myös
ne kaupat, jotka ehdit syöttää käsin. Ohjelma ei yritä tunnistaa niitä itse.
Tapahtumat-välilehdellä omat kirjaukset on merkitty pisteellä (`•`) ja
sinisellä, joten kahteen kertaan kirjattu tapahtuma näkyy siellä rinnakkain
vientirivin kanssa. Poista oma kirjaus hiiren oikealla painikkeella tai
Delete-näppäimellä (vahvistetaan). Vientirivejä ei voi poistaa, koska ne
tulevat Nordnetin tiedostosta.

## Yläreunan kortit

| Kortti | Pääluku | Alarivi |
| --- | --- | --- |
| **Salkun arvo** | omistusten markkina-arvo | hankinta-arvo |
| **Oma pääoma** | markkina-arvo + kassa + merkintävaraukset | nettotalletukset |
| **Luotto** | käytössä oleva luotto | velkaantumisaste |
| **Tuotto alusta** ▾ | oma pääoma − nettotalletukset | TWR salkku % · opo % |
| **Päivän muutos** ▾ | oman pääoman muutos viimeisenä kaupankäyntipäivänä (rahasto: edellisestä julkaistusta arvosta, krypto: liukuva 24 h) | päivä · salkku % · opo % |
| **Tuotto kuukaudessa** ▾ | tuotto € viimeiseltä kuukaudelta | jakso · TWR salkku % · opo % |
| **Tuotto YTD** ▾ | tuotto € kuluvan vuoden alusta | jakso · TWR salkku % · opo % |
| **Tuotto vuodessa** ▾ | tuotto € viimeiseltä vuodelta | jakso · TWR salkku % · opo % |

Tuottokorttien luvut ovat samat kuin Tuottojaksot-taulukon vastaavilla
riveillä (*1 pv*, *1 kk*, *Vuoden alusta*, *1 vuosi*, *Alusta*) — testit
varmistavat tämän. ▾-painikkeesta valitaan kortille enintään kolme
vertailuindeksiä (ks. [*Vertailuindeksit*](#vertailuindeksit)). YTD-jakso vaihtuu itsestään
vuodenvaihteessa.

**Rahastot päivän muutoksessa.** Rahaston päivän arvo julkaistaan vasta
seuraavana päivänä tai myöhemmin (esim. perjantain arvo maanantaina), joten se
on jo mukana arvopäivänsä päätöksessä, kun se näkyy ensimmäisen kerran.
Päivän muutos (kortti ja *1 pv*) lasketaan rahastoille siksi kuten
Nordnetissa: odotettu arvo on edellisen arkipäivän arvo (tiistaina
maanantain), ja sitä verrataan edelliseen saatuun arvoon, joka voi olla
useamman päivän takaa. Jos odotettua arvoa ei vielä ole, rahaston muutos on
laskuissa nolla. Omistukset-rivi näyttää silti aina rahaston viimeisimmän oman
muutoksen; rivin työkaluvihje kertoo, mistä arvosta se on mitattu ja onko se
mukana päivän muutoksessa. Uusi arvo tunnistetaan kurssikannan
päivämäärästä: kun Yahoo tai Nordnet tuo uudemmalle päivälle päivätyn arvon,
viimeisin muutos siirtyy sen ja edellisen arvon väliin. Pidemmät jaksot (*1 vk*
alkaen) mitataan päivämäärien mukaan, joten jokainen arvonmuutos on niissä
kerran. Muutos koskee vain osuuksia, jotka omistettiin jo edellisen julkaistun
arvon päivänä: sen jälkeen ostetut hankittiin uudemmalla arvolla, eikä niille
kuulu sitä edeltävää muutosta.

**Salkku % ja opo %.** Molemmat ovat aikapainotettuja (TWR), joten talletusten
ajoitus ei vaikuta niihin. Ero on siinä, minkä tuottoa mitataan:

| | Mitä mittaa | Mukana | Ei mukana |
| --- | --- | --- | --- |
| **salkku %** | pelkät arvopaperit | kurssimuutokset, nettosingot, kaupankäyntikulut | kassa, luotto, korot |
| **opo %** | oma pääoma | kaikki edellä + luoton vipu ja korot | talletukset/nostot |

Salkku % on vertailukelpoinen indeksien kanssa (niissäkään ei ole vipua) ja
vastaa Nordnetin tilin %-tuottoa, joka Nordnetin ohjeen mukaan huomioi "vain
tilillä olevien instrumenttien kehityksen". Luotolla vivutettuna opo % heiluu
enemmän molempiin suuntiin. Päiväkaava: `h = (M_t − K_t + D_t) / M_(t−1) − 1`
(`M` markkina-arvo, `K` päivän nettoostot kuluineen, `D` nettosingot).

Nordnetin lukua ei yleensä saa toistettua sentilleen: Nordnet ei julkaise
tarkkaa kaavaansa eikä päiväkohtaisia arvojaan, joten pieni ero jää
selittämättä.

**Miksi ero voi olla suuri.** Luotolla vivutetussa salkussa salkku % ja opo %
voivat erota paljon. Ero syntyy vivusta (vipu = markkina-arvo / oma pääoma),
ei pienen pääoman päivistä — ne on rajattu ketjun ulkopuolelle (ks. [*Oman
pääoman tuotto*](#oman-pääoman-tuotto)). Esimerkiksi kaksinkertaisella vivulla arvopapereiden −13 %
vuosi on omalle pääomalle noin −25 %, ja se vaatii +33 % pelkästään
palautuakseen. Lisäksi luoton korot pienentävät vain opo %:ia.

## Omistusnäkymä

Kaksoisnapsautus Omistukset- tai Suljetut positiot -taulukon rivillä (tai
rivin valinta ja Enter) avaa arvopaperin oman ikkunan (myös
Tapahtumat-välilehden rivin valikosta: *Näytä arvopaperi*). Ikkunoita voi olla auki useita rinnakkain, ja ne
päivittyvät jokaisen latauksen jälkeen.

* **Otsikko:** kurssi (päivänsisäinen kellonaikoineen tai päätöskurssi),
  päivän muutos, Yahoo-tunnus, ISIN, laji ja valuutta.
* **Tunnusluvut:** määrä, markkina-arvo, FIFO-hankinta-arvo,
  keskihankintahinta, avoin ja toteutunut tuotto, osingot (brutto),
  lähdeverot, kokonaistuotto (avoin + toteutunut + osingot), XIRR, osuus
  salkusta, omistusaika sekä 52 viikon ylin ja alin (päätöskurssit euroina
  viimeisen 365 päivän ajalta nykyinen kurssi mukaan lukien) ja kurssin
  etäisyys ylimmästä. Kaikkien arvopapereiden avoimet ja toteutuneet
  tuotot sekä osingot summautuvat täsmälleen salkun vastaaviin lukuihin
  (testit varmistavat tämän).
* **XIRR** lasketaan vain nykyiseltä omistusjaksolta eli siitä, kun omistus
  viimeksi oli nolla: kokonaan myyty ja myöhemmin uudelleen ostettu
  arvopaperi antaisi muuten koko historiasta harhaanjohtavan luvun (aiemmat
  lyhyet kaupat voivat nostaa sen satoihin prosentteihin). Sitä ei lasketa
  myydylle, alle 30 päivän jaksolle eikä, jos arvopaperia on siirretty
  tilille tai pois (esim. lisäosakkeet), koska siirrolla ei ole kassavirtaa.
* **Kurssikäyrä** euroina päätöskursseista, jaksot 1 vk – 5 v ja
  *Omistusaika* (vanhimmasta jäljellä olevasta erästä). *1 pv* piirretään
  viimeisimmän kaupankäyntipäivän 5 minuutin kursseista (kryptoilla
  viimeiset 24 h), jotka haetaan Yahoosta vasta painiketta painettaessa,
  pidetään vain muistissa (enintään 5 min) eikä talleteta kantaan. Muutos ja
  katkoviiva ovat edellisestä päätöskurssista kuten omistusrivillä; jos
  käyrä on eri päivältä kuin omistuksen kurssi (esim. offline-tilassa
  ladattu salkku), muutos mitataan päivän ensimmäisestä kurssista.
  Offline-tilassa päivän käyrää ei haeta. Ostot ▲ ja myynnit ▼
  näkyvät hintaan kuluineen, keskihankintahinta katkoviivana. Jakson muutos
  mitataan jaksoa edeltävästä viimeisestä kurssista kuten tuottojaksoissa.
* **Hankintaerät** (FIFO), **Myynnit** kunkin myynnin tuloksineen ja
  arvopaperin **Tapahtumat**. Myynneissä kulut ovat omana sarakkeenaan:
  myyntihinta − kulut = luovutushinta. Erätaulukon *Hinta kuluineen*
  -solun vihje erittelee kurssin ja oston kulut (€/kpl sekä erän jäljellä
  olevien kappaleiden osuuden). Nordnetin viennin kulut ovat euroina myös
  ulkomaisissa kaupoissa (tarkistettu USD- ja SEK-kaupoista).
* **Hankintameno-olettama** erätaulukossa: 20 % erän nykyarvosta, 40 %
  kun erä on omistettu vähintään 10 vuotta. ✓ merkitsee erät, joilla
  olettama on todellista hankintamenoa edullisempi (vain voitolliset:
  olettamalla ei voi syntyä tappiota). *Verotettava €* on arvio
  luovutusvoitosta, jos erä myytäisiin nykykurssilla: arvo − edullisempi
  hankintameno. Myyntikuluja ei ole huomioitu; luku on informatiivinen.
* **Tuotto jaksoittain** samoilla jaksoilla kuin Tuottojaksot-taulukossa:
  alkuarvo (määrä × kurssi jaksoa edeltävänä päivänä), ostot, myynnit,
  osingot ja loppuarvo. Tuotto € = loppuarvo − alkuarvo − ostot + myynnit +
  osingot (brutto); lisäosakkeet ja muut maksuttomat siirrot sisään ovat
  tuottoa. Tuotto % = tuotto / (alkuarvo + ostot) — ei aikapainotettu, joten
  ostojen ajoitus vaikuttaa siihen. *Kurssi %* on pelkkä kurssimuutos.
  Testi varmistaa, että kaikkien arvopapereiden (myös jo myytyjen)
  jaksotuotot summautuvat realisoitumattoman tuoton muutokseen +
  toteutuneisiin myynteihin + osinkoihin.
* **Osingot:** vuosittain brutto, verot, netto ja €/osake (irtoamispäivän
  mukaan); Yahoon tuleva tai viimeisin irtoamis- ja maksupäivä sekä
  vuosiosinko euroina; tämän vuoden vielä tulossa oleva arvio (sama kuin
  Osingot-välilehden Tuleva-sarakkeessa); osinkotuotto hankinta-arvolle
  (12 kk osingot €/osake × määrä / FIFO-hankinta-arvo) ja nykykurssilla.
* **Yhtiö:** tunnusluvut Yahoo Financesta — markkina-arvo, P/E (myös
  ennuste), P/B, EV/EBITDA, liikevaihto, EBITDA, nettotulos-%, EPS, ROE,
  kahden viimeisen tilinpäätöksen liikevaihto, EBIT, liikevoitto (ja -%) ja
  nettotulos, oma pääoma / osake, velka / oma pääoma, osinko, osinkosuhde,
  52 viikon vaihteluväli, beta, toimiala ja henkilöstö. Haetaan kerran
  päivässä omistuksessa oleville osakkeille (ei rahastoille eikä
  kryptoille) ja talletetaan kantaan, joten näkymä toimii myös offline.
  Puuttuvat luvut jätetään pois (pankeilla ei ole EBITiä). Huomioita:
  Yahoon raporttipäivä on usein viimeisin *julkaistu* raportti, joten se
  näytetään seuraavana vain, jos se on tulevaisuudessa, muuten
  "viimeisin raportti … seuraava ei vielä tiedossa". Yahoon
  `dividendYield` on prosentteina eikä osuutena, joten osinkotuotto
  lasketaan itse (vuosiosinko / kurssi). Tiedot ovat Yahoon
  epävirallisesta rajapinnasta eikä niitä ole tarkistettu.
* **Analyytikot** (Yhtiö-välilehdellä): Yahoon suositusjakauma kuluvalta
  kuukaudelta (vahva osto lasketaan ostoksi ja vahva myynti myynniksi),
  Yahoon yhteenveto asteikolla 1–5, tavoitehintojen mediaani ja ero
  nykykurssiin, matalin ja korkein tavoitehinta sekä analyytikoiden määrä.
  Sama lyhyesti Omistukset-listassa nimen alla pienellä:
  *osto/pito/myynti | tavoitehintojen mediaani (ero nykykurssiin)* (esim.
  "11/6/2 | 35,75 € (+29,4 %)"; ero = mediaani / rivin kurssi − 1), ja
  erittely nimen työkaluvihjeessä. Suomalaisilla pienyhtiöillä
  analyytikoita on usein vain 1–3, ja Yahoon yhteenveto voi perustua eri
  hetken tietoihin kuin jakauma. Kyse on kolmansien osapuolten
  näkemyksistä, ei ohjelman suosituksista.

Hintalähteen vaihto on ikkunan painikkeessa ja Omistukset-rivin oikean
napin valikossa.

## Mistä luvut tulevat

Kaikki lasketaan **tapahtumavienneistä** (Nordnetin
`transactions-and-notes-export.csv`, kansiossa `data/import/`).
Historia alkaa viennin **ensimmäisestä tapahtumasta** — sitä ennen salkku oli
tyhjä. Aloituspäivää ei ole kirjoitettu asetuksiin, vaan se luetaan aina
datasta, joten vanhemman viennin tuominen siirtää aloituksen itsestään
taaksepäin. Jokainen luku on johdettu tapahtuma tapahtumalta siitä eteenpäin —
mitään ei ole syötetty käsin.

* **Hankinta-arvo ja tuotto lasketaan FIFO-periaatteella**: jokainen osto
  kirjautuu omaksi eräkseen, ja myynti kuluttaa aina vanhinta jäljellä olevaa
  erää. Sekä realisoitunut että realisoimaton tuotto perustuu tähän. Erän
  hinta sisältää juuri sen oston kulut, mikä vastaa verottajan
  hankintameno-periaatetta (hankintameno = ostohinta + ko. oston kulut, erä
  kerrallaan). Myyntikulut eivät kohdistu erään vaan koko kauppaan, joten ne
  vähennetään kertaalleen luovutushinnasta.
* **Keskihankintahinta** (Omistukset-taulukon *Keski-hinta €*) lasketaan
  rinnalla omana kirjanpitonaan, mutta se on vain informatiivinen näyttöluku
  — ei tuottolaskennan peruste. Kahdella eri hintaan ostetulla erällä nämä
  kaksi antavat eri realisoituneen tuloksen; FIFO on se, joka näkyy luvuissa.
* **Osingot kohdistuvat hankintaeriin.** Osinko jaetaan osinkoon
  oikeutetuille osakkeille (Nordnetin osinkorivin *Määrä*) vanhimmasta erästä
  alkaen, ja myynti vie myydyn osuuden osingot mukanaan. Omistukset-taulukon
  *Osingot €* ja *Kokonaistuotto €* koskevat siis vain nykyisiä osakkeita:
  jos yhtiö on myyty kokonaan ja ostettu myöhemmin uudelleen, aiemman
  omistuksen osingot (kuten sen myyntivoittokaan) eivät näy rivillä. Ne ovat
  silti mukana salkun osingoissa, Osingot-sivulla ja kaikissa tuottoluvuissa.
* **Ajoitus** on kauppapäivä, ei maksupäivä. Arvopaperi ja raha vaihtavat
  paikkaa samana päivänä, jolloin oma pääoma ei heilahda selvitysviiveestä.
* **Oma pääoma** = markkina-arvo + kassa + merkintävaraukset. Kassa on
  negatiivinen kun luottoa on käytössä.

### Oman pääoman tuotto

Pääoman muutos ei ole tuotto: talletus kasvattaa pääomaa tuottamatta mitään.
Jokainen jakso lasketaan siksi kolmella tavalla (välilehti *Tuottojaksot*):

| Luku | Kaava | Mihin sopii |
| --- | --- | --- |
| **Tuotto €** | pääoman muutos − jakson nettotalletukset | euromääräinen tulos |
| **Tuotto % (TWR)** | päivätuotot `r = (E_loppu − F) / E_alku − 1` ketjutettuna | vertailu indeksiin |
| **Yksinkertainen %** | tuotto € / pääoma jakson alussa | nopea suuruusluokka |
| **XIRR** | sisäinen korkokanta kassavirroista | oman ajoituksen onnistuminen |

`E` = oma pääoma, `F` = päivän nettotalletus. XIRR lasketaan koko historialle,
kolme muuta jaksoittain.

**Arvopaperisiirrot** toiselta välittäjältä tai toiselle (`AP PANO` ja
`AP OTTO` ilman rahaliikennettä) ovat talletuksia ja nostoja siirtopäivän
markkina-arvolla: osakkeiden tulo tilille ei ole tuottoa eikä lähtö
tappiota, ja nettotalletukset muuttuvat siirron arvolla. Sisään siirretyn
erän hankinta-arvoksi tulee sama siirtopäivän arvo (seurantaa varten —
alkuperäistä verotuksellista hankintamenoa ohjelma ei tiedä). Ulos
siirretyn erän arvonmuutos hankinnasta siirtoon näkyy Yhteenvedossa
rivillä *Muut erät*. Siirtoa arvostetaan vain, jos osakkeelle on enintään
viikon vanha kurssi; muuten (esim. listalta poistetun osakkeen poisto)
rivi ei ole virta ja siitä tulee huomautus. Jos osakkeella ei ole vielä
yhtään kurssia (listautuu vasta siirron jälkeen), siirto arvostetaan sen
ensimmäisellä kurssilla enintään 10 päivän päästä. Kehitys-kaavio, päivän
muutos ja omistuksen jaksotuotto arvostavat tällaisen osakkeen (myös
vaihdossa saadun) samalla kurssilla jo ennen listautumista, jotta arvo ei
putoa välillä nollaan. Yhtiötapahtumien toimitukset
(`JÄTTÖ SIIRTO`), bonusosakkeet, osakevaihdot ja merkintäsitoumukset eivät
ole siirtoja.

Jakso mitataan aina **jaksoa edeltävästä päivästä**, jotta ensimmäisen päivän
oma muutos kuuluu jaksoon. Kun jakso ulottuu salkun aloitukseen, edeltävää
päivää ei ole: silloin lähtökohta on tyhjä tili (0 €), jolloin myös
ensimmäisen päivän kulut ovat mukana tuotossa. Sama vertailukohta on sekä
Tuottojaksot-taulukossa että Kehitys-kaaviossa, ja testit varmistavat että ne
antavat saman luvun.

*Yksinkertainen %* jätetään näyttämättä (`–`), jos jakson alun pääoma on
mitättömän pieni. Jos tili on välillä ollut käytännössä tyhjä,
parinkymmenen euron nimittäjä tuottaa nelinumeroisia prosentteja, jotka
näyttävät taulukossa oikeilta luvuilta mutta eivät kerro mitään.

Sama kynnys koskee **TWR-ketjua** (sekä opo % että salkku %): päivää ei
ketjuteta, jos edellisen päivän oma pääoma (salkku %:lla markkina-arvo) on
alle 2 % siihenastisesta huipusta, vähintään 10 € (`engine.equity_floor`).
Esimerkiksi jos salkun huippu on ollut 10 000 €, kynnys on 200 €: lähes
tyhjän tilin pääoman putoaminen koron takia 37 eurosta 11 euroon ei vaikuta
tuottoprosenttiin. Tällainen päivä aloittaa uuden ketjun.

### Sudenkuopat, jotka on hoidettu

**Listautumisantien merkintämaksut.** Nordnet varaa merkintämaksun tililtä
`NOSTO`-rivinä ja palauttaa sen `TALLETUS`-rivinä. Nämä eivät ole oikeaa
rahaliikennettä. Jos ne laskettaisiin ulkoisiksi kassavirroiksi, tuottoluvut
heittäisivät tuhansia euroja. Ohjelma tunnistaa ne tapahtumatekstistä
(`internal_flow_pattern` asetuksissa), jättää ne pois kassavirroista ja
kirjaa varauksen saamiseksi — niin oma pääoma ei notkahda niinä päivinä.

**Merkintäsitoumukset arvopapereina.** Sama anti tuottaa viennissä myös
`JÄTTÖ SIIRTO`- ja `AP OTTO`-rivejä nollahintaisista "arvopapereista"
(esim. `<YHTIÖ> MERKINTÄSITOUMUS LISTA YA`). Ne on suodatettu pois
positioista.

<a id="arvopaperin-vaihto"></a>**Arvopaperin vaihto.** Kun arvopaperi muuttuu toiseksi (esim. omana
ISIN-koodinaan kirjattujen bonusosakkeiden yhdistely pääsarjaan), viennissä
on pari
`VAIHTO AP-OTTO` + `VAIHTO AP-JÄTTÖ` samalla päivällä ja tapahtumatekstillä.
FIFO-erät siirtyvät hankintamenoineen ja -päivineen uudelle arvopaperille
(kappalemäärä vaihtosuhteella), eikä vaihto synnytä realisoitunutta tulosta.
Saman päivän rivit järjestetään Nordnetin
tunnuksen mukaan, joten pari yhdistetään kumpaan järjestykseen tahansa. Jos
parin toinen puoli puuttuu (esim. vienti päättyy kesken), ohjelma varoittaa
siitä eikä hankintameno katoa hiljaa.

Saman päivän ja tekstin rivit ovat yksi vaihtoryhmä, joka voi olla myös:

- **Fuusio (N → 1):** usea arvopaperi yhdistyy yhdeksi. Kaikkien erät
  siirtyvät uudelle paperille. Sen kappaleet jaetaan lähtevien kesken niiden
  vaihtopäivän arvon suhteessa, ja hankintameno säilyy kokonaan.
- **Jakautuminen (1 → N):** yksi paperi jakautuu useaksi. Hankintameno
  jaetaan tuleville papereille niiden arvon (kappaleet × kurssi) suhteessa.
  Esim. 1 000 € → 50 × 12 € = 600 € ja 20 × 20 € = 400 €. Uusi paperi
  listautuu usein vasta seuraavana päivänä, joten kurssiksi käy ensimmäinen
  tallennettu päätöskurssi enintään 10 päivän sisällä vaihdosta. Vaihtoa
  edeltävä kurssi kelpaa enintään 7 päivää vanhana (pörssikurssi tai, jos
  pörssidata on lakannut päivittymästä, uudempi oma kauppahinta). Paperille,
  jolla ei ole pörssikurssia lainkaan, käy oma kauppahinta iästä riippumatta. Jos jollekin tulevalle
  paperille ei löydy kurssia, jakoa ei arvata: ohjelma varoittaa, ja koko
  hankintameno jää ensimmäiselle paperille, kunnes kurssi löytyy.

Jako tehdään aina tallennetuilla päätöskursseilla, ei päivänsisäisillä, jotta
Omistukset-taulukko ja päivän muutos käsittelevät vaihdon samoin.

**Lisäosakkeet.** `BONUS SHARE DELIVERY a:b` -rivi tuo osakkeita ilman
rahaliikennettä. Ansaitsevien osakkeiden (vanhimmat `kpl × a/b`) hankintameno
jaetaan niiden ja lisäosakkeiden kesken, ja lisäosakkeet saavat ansaitsevien
hankintapäivän: 100 kpl à 8,00 € + 10 lisäosaketta = 110 kpl à 7,2727 €
(Nordnet näyttää pyöristettynä 7,27). Kokonaishankintameno ei muutu, mutta
osittaisen myynnin FIFO-tulos osuu oikein.

**Myöhässä kirjatut siirrot.** Listautumisannin lisäosakkeiden
kauppapäiväksi voi viennissä olla merkitty alkuperäinen merkintäpäivä, vaikka
ne tulivat tilille vasta noin vuotta myöhemmin. Rahaton arvopaperisiirto,
joka on kirjattu yli 7
päivää kauppapäivän jälkeen, ajoitetaan siksi **kirjauspäivään** —
muuten osakkeet olisivat salkussa vuoden etuajassa ja esim. vuodenvaihteen
oma pääoma (YTD:n lähtökohta) lisäosakkeiden arvon verran Nordnetin silloista
lukua suurempi.
Verotuksellinen hankintapäivä (ansaitsevien osakkeiden päivä) säilyy erässä.

<a id="tunnistamattomat-vientirivit"></a>**Tunnistamattomat vientirivit.** Rivit, joita ohjelma ei osaa käsitellä
oikein, näkyvät Tiedot-välilehden alussa kohdassa *Tunnistamattomat
vientirivit*, ja välilehdessä on silloin varoituskuvake. Tällaisia ovat
tuntematon tapahtumatyyppi (vaikuttaa vain kassaan), Nordnetin mitätöimä
tapahtuma (`Mitätöintipäivä`; rivi on silti mukana laskennassa, koska
mitätöinnin rivimuotoa ei ole vielä nähty oikeassa viennissä), osto tai myynti
ilman kappalemäärää, arvopaperitapahtuma ilman arvopaperia, rivi, jonka
päivämäärää ei voi lukea (ei mukana laskennassa) sekä rivi, jonka jotakin
lukua ei voi lukea (mukana laskennassa, kentän arvona 0). Tapahtumatyyppi
tunnistetaan kokonaisena sanana: tunnetulla tyypillä alkava muu tyyppi
(esim. `TALLETUSKORKO`) on tuntematon eikä talletus. Laskentaa ei muuteta niiden
vuoksi. Linkki **Kopioi rivit leikepöydälle** kopioi rivit kaikkine kenttineen,
jotta niille voi pyytää tunnistuksen.

**Yhteenvedon YTD-välilehti.** *Realisoitumaton (muutos)* on realisoitumattoman
tuoton muutos vuoden alusta (nykyinen miinus jaksoa edeltävän päivän
päätöksen arvo, `DaySnapshot.unrealized`), ei koko historian luku. Näin
välilehden erät summautuvat *Tuotto yhteensä* -riviin kuten Alusta-välilehdellä.
Hankinta- ja markkina-arvo ovat molemmilla välilehdillä tämänhetkinen tilanne.

## Osingot

**Osingot**-painike avaa oman koko ikkunan sivun (takaisin `Esc`illä). Siellä
on kaksi taulukkoa, jotka vastaavat eri kysymyksiin:

**Toteutunut osinkohistoria (aiemmat vuodet)** on tapahtumaviennistä: yhtiö ×
vuosi, solussa bruttosinko. Mukana vain **päättyneet** vuodet — kuluva,
kesken oleva vuosi näkyy alemmassa taulukossa, jottei valmiiden vuosien rinnalle
tule keskeneräistä saraketta. Ennakonpidätys ja netto näkyvät vain
yhteenvetorivillä ja -sarakkeella.

**Kuluva vuosi: toteutunut ja loppuvuoden arvio**:

| Sarake | Mistä tulee |
| --- | --- |
| **Mennyt brutto** | tänä vuonna jo saadut osingot, tapahtumaviennistä |
| **Ennakonpidätys**, **Mennyt netto** | toteutuneiden osinkojen pidätys ja netto |
| **Tuleva (loppuvuosi)** | arvio jäljellä olevalle vuodelle, vain avoimille Yahoo-tunnuksellisille positioille — vain brutto, koska pidätystä ei vielä tiedetä |
| **Vuosi yhteensä** | Mennyt brutto + Tuleva |
| **Kaikki vuodet brutto** | koko historian maksetut + Tuleva, eli kaikki tiedossa olevat |
| **Kaikki vuodet netto** | koko historian maksetut pidätysten jälkeen — Tuleva ei mukana |

Kaksi viimeistä saraketta koskevat kaikkia vuosia; ne erottuvat kuluvan
vuoden sarakkeista sävytetyllä taustalla ja reunaviivalla.
Yhtiöt, joilta ei tänä vuonna tule osinkoa (esim. jo myydyt), ovat yhdellä
rivillä *Muut yhtiöt (aiemmat vuodet)*, jossa on vain koko historian luvut.
Siksi *Yhteensä*-rivin koko historian sarakkeet kattavat koko salkun.

Ylemmän taulukon *Yhteensä* ja alemman *Mennyt brutto* summautuvat tarkalleen
Yhteenvedon riviin *Osingot (brutto)*, ja *Kaikki vuodet netto* on sama
luku pidätysten jälkeen — sama data, vain eriteltynä. Testi lukitsee tämän
senttiä myöten.

**Miten "Tuleva" lasketaan.** Yahoon `Ticker.info` kertoo yhtiön **vuosiosingon
per osake** sekä seuraavan irtoamispäivän. Loppuvuodelle jäävä osuus saadaan
vähentämällä vuosiosingosta ne osingot, jotka ovat tänä vuonna jo irronneet
(Yahoon oma irtoamispäivähistoria, sama data joka tulee kurssihaun mukana).
Näin myös useasti vuodessa maksavan yhtiön **kaikki** jäljellä olevat maksut
ovat mukana — Kesko maksaa neljästi ja Huhtamäki kahdesti vuodessa, joten
pelkkä "seuraava maksu" aliarvioisi alkuvuodesta moninkertaisesti. Irtoamispäivä
ratkaisee vain sen, onko loppuvuonna enää maksuja tulossa.

Arviolla on tiedostettu rajoitus: kesken vuotta ostetulla osakkeella
alkuvuoden maksuja ei tiedetä (kurssihistoria alkaa vasta ostopäivästä), jolloin
arvio putoaa varovaisesti yhteen maksuun. Vuosijako on sen sijaan
yhtenäinen: sekä vähennys että *Mennyt* käyttävät irtoamispäivää, sillä
Nordnetin osinkorivin kauppapäivä on irtoamispäivä (kirjauspäivä on
maksupäivä). Siksi jo irronnut mutta vielä maksamaton osinko kuuluu
*Tuleva*-sarakkeeseen, kunnes Nordnetin osinkorivi ilmestyy vientiin — myös
joulukuussa irtoava ja tammikuussa maksettava osinko lasketaan irtoamisvuodelle.
Jos juuri irronneen osingon määrää ei vielä tiedetä (Yahoon osinkohistoria
jäljessä eikä viimeisimmän osingon määrää kerrota), yhtiölle ei tehdä
arviota lainkaan: vuosiosinko ei ole yhden maksun määrä. Tuleva on silti
arvio, ei kirjanpitoa.

**Omana ISIN-koodinaan kirjatut bonusosakkeet** voi näyttää osinkosivulla
yhtenä rivinä saman yhtiön tavallisten osakkeiden kanssa (kenttä
`dividends_with`, ks. [*Tunnuskartta*](#tunnuskartta)): taloudellisesti kyse on samasta
yhtiöstä. Pääsarjaan yhdistelyn jälkeen ne ovat muutenkin
tavallisia osakkeita (ks. [*Arvopaperin vaihto*](#arvopaperin-vaihto)).

Toteutunut osinkohistoria tulee samasta kurssihausta kuin päätöskurssitkin.
Eteenpäin katsova ennuste vaatii oman kevyen hakunsa — ks. [*Kurssien haku*](#kurssien-haku).

## Vertailuindeksit

Käytettävissä on neljätoista vertailukohdetta: OMX Helsinki GI, OMX Helsinki
Cap GI, OMXH25, OMXH25 GI, OMX Tukholma, Euro Stoxx 50, Stoxx Europe 600, DAX,
S&P 500, Nasdaq Composite, MSCI World, MSCI kehittyvät markkinat sekä kaksi
Nordnetin omaa indeksirahastoa (Suomi ja Maailma) — nämä vastaavat
kysymykseen "olisiko sama raha tuottanut paremmin Nordnetin omassa
rahastossa". Kaikki haetaan ja pidetään välimuistissa, joten valinnan
vaihtaminen näkyy heti ilman uutta verkkohakua.

**OMXH25 GI haetaan Nasdaq Nordicista**, ei Yahoosta: Yahoo tuntee tunnuksen
`^OMXH25GI`, mutta antaa siitä vain päivän viimeisimmän arvon ilman historiaa.
Nasdaqin julkinen rajapinta (ei kirjautumista) antaa koko päivähistorian
(`config.NASDAQ_INDEXES`, `salkku/nasdaq.py`). Tarkistus 20.10.2026:
päätöskurssi 10 505,31 täsmäsi Yahoon arvoon, historia ulottuu vuosia taaksepäin, ja
GI tuotti joka vuosi 3,4–4,7 %-yksikköä enemmän kuin OMXH25-hintaindeksi
(osingot). Nasdaqin vastauksen otsakkeen "edellinen päätös" voi olla
vanhentunut pitkällä aikavälillä haettaessa — ohjelma käyttää vain päivärivejä.

Valinta tehdään kuudessa paikassa, kussakin erikseen:

| Paikka | Valinta | Mitä näyttää |
| --- | --- | --- |
| Kehitys-kaavio, **Vertailuindeksit ▾** | monta | vertailukäyrä |
| **Tuotto alusta** -kortti, ▾ | enintään 3 | tuotto salkun aloituksesta |
| **Tuotto kuukaudessa** -kortti, ▾ | enintään 3 | tuotto viimeiseltä kuukaudelta |
| **Tuotto YTD** -kortti, ▾ | enintään 3 | tuotto kuluvan vuoden alusta (mitattuna edellisen vuoden viimeisestä päivästä) |
| **Tuotto vuodessa** -kortti, ▾ | enintään 3 | tuotto viimeiseltä vuodelta |
| **Päivän muutos** -kortti, ▾ | enintään 3 | muutos edellisestä päätöskurssista |

Kortin vertailurivillä on indeksin oma muutos-% ja euromäärä, joka vastaa
kysymykseen "entä jos oma pääomani olisi ollut indeksissä tällä jaksolla":
jakson alun oma pääoma sijoitetaan indeksiin ja jakson talletukset ja nostot
ostavat ja myyvät sitä (Tuotto alusta -kortilla alku on 0 €, jolloin luku on
sama kuin kaavion *samat talletukset* -simulaatiossa). Euromäärä on siis
suoraan rinnastettavissa kortin omaan lukuun, ja Päivän muutos -kortilla se
on oma pääoma × indeksin päivämuutos.

Vertailu mitataan aina samalta ajalta kuin salkun oma luku. Jos indeksin data
ei ulotu yhtä pitkälle, nimen perään tulee **`*`** ja tooltip kertoo miksi.
Syitä on kolme:

* **Data alkaa salkun jaksoa myöhemmin** — esim. Nordnet Suomi Indeksin data
  alkaa Yahoossa vasta 7.3.2022.
* **Tuorein kurssi on salkun kursseja vanhempi.** Päivän muutos -kortilla
  mikä tahansa ero riittää merkintään, koska kysymys on nimenomaan "sama
  päivä vai ei".
* **Jakson loppupiste on vanhentunut.** Tuotto alusta/kuukaudessa/YTD/vuodessa
  -korteilla merkintä tulee vasta yli viiden päivän viiveestä: osa indekseistä
  (rahastojen NAV) julkaisee kurssin rutiinisti 1–2 päivää jäljessä, mikä ei
  ole ongelma, mutta pidempi katko tekee %-luvusta hiljaa harhaanjohtavan.
  Näin kävi oikeasti: Nordnet Suomen datassa on 45 päivän aukko 10.5.–24.6.2024.

Ohjelma ei täytä indeksidatan sisäisiä aukkoja: haku tarkistaa vain sarjan
alku- ja loppupään, joten keskelle jäänyt katko jää tietokantaan. Kaavio ei
kaadu siihen — viimeisin tunnettu kurssi pysyy voimassa aukon yli — ja
`*`-merkintä kertoo jos aukko osuu jakson loppuun.

Kaaviossa vertailu toimii kolmessa näkymässä, kussakin eri tavalla:

| Näkymä | Mitä indeksikäyrä esittää |
| --- | --- |
| **Tuotto % (TWR)** | indeksin oma tuotto samalta jaksolta |
| **Tuotto €** | mihin *samat talletukset samoina päivinä* olisivat indeksissä johtaneet — muutos juuri sillä jaksolla |
| **Oma pääoma** | sama simulaatio euroina, mutta käyrä siirretty alkamaan salkun omasta arvosta jakson alussa |
| Salkun arvo | ei vertailua |

Indeksipisteitä ei voi verrata euroihin sellaisenaan, joten eurovertailu
lasketaan simuloimalla: jokainen talletus ostaa indeksiosuuksia sen päivän
kurssiin ja nosto myy niitä. Näin syntyvä käyrä vastaa kysymykseen "entä jos
olisin laittanut samat rahat samoina päivinä indeksiin". Sarjan nimessä lukee
*samat talletukset*, jottei sitä sekoita indeksin omaan tuottoon.

**Oma pääoma -näkymän vertailuviiva on jaksoittain kohdistettu** (paitsi
Alusta-jaksolla, jossa kohdistusta ei tarvita): simulaatio on aina laskettu
koko salkun historian ajalta, mutta lyhyemmällä jaksolla (esim. "1 vuosi")
käyrä siirretään pystysuunnassa alkamaan samasta arvosta kuin salkun oma Oma
pääoma jakson alussa, jotta käyrien *muoto* olisi silmämääräisesti
vertailukelpoinen. Jakson sisäinen nousu/lasku on siis edelleen aito (uudet
talletukset ostavat indeksiosuuksia oikeina päivinä), mutta alkupiste ei
tarkoita "kaikki talletukset alusta indeksiin" vaan "salkun silloinen arvo
indeksiin jakson alusta". Tuotto €:ssä vastaavaa kohdistusongelmaa ei ole:
sen nollakohta on aina jakson alku, joten näytetty luku on suoraan koko
simulaation muutos juuri sinä jaksona.

Salkun arvo jätetään vertailun ulkopuolelle tarkoituksella: se on pelkkä
arvopapereiden markkina-arvo ilman kassaa, eikä sille ole vastinetta
simulaatiossa.

Valinnat tallentuvat tiedostoon `data/settings.json` (`active_benchmarks`,
`kpi_total_benchmarks`, `kpi_month_benchmarks`, `kpi_ytd_benchmarks`,
`kpi_year_benchmarks`, `kpi_day_benchmarks`). Sinne voi myös lisätä omia indeksejä
`benchmarks`-luetteloon Yahoo-tunnuksella. Samaan tiedostoon muistetaan myös
viimeksi valittu välilehti, mittari ja jakso (`default_tab`, `default_metric`,
`default_period`, `default_summary_tab`).

**Vertailussa kannattaa muistaa**, että GI-indeksit (OMX Helsinki GI, Cap GI,
OMXH25 GI) ovat tuottoindeksejä eli sisältävät osingot, kun taas OMXH25 ja
useimmat muut ovat hintaindeksejä. Salkun oma tuotto sisältää osingot, joten
GI on rehellisin vertailukohta.

## Kurssien haku

Päivän päätöskurssi katsotaan saatavaksi vasta **klo 19:00 jälkeen (ma–pe)**.
Yhdysvalloissa noteeratuille tunnuksille (dollarimääräiset omistukset ja
vertailuindeksit, esim. S&P 500) raja on **klo 23:30**, koska New Yorkin pörssi
sulkeutuu vasta klo 23 Suomen aikaa — muuten kesken päivän haettu kurssi
tallentuisi päätöskurssiksi. Ennen rajaa ja viikonloppuisin viimeisin odotettu
päätöskurssipäivä on edellinen pörssipäivä. Jos välimuistissa on jo tuon
päivän kurssi, sen tunnuksen päätöskursseja ei haeta uudelleen. Käynnistys
hakee silti aina samat asiat kuin `F5`: puuttuvat päätöskurssit,
päivänsisäiset kurssit ja rahastojen arvot (`--offline` ohittaa haun).

<a id="kryptovaluutat"></a>**Kryptovaluutat** (Yahoon `XXX-EUR`-tyyppiset tunnukset) noteerataan
ympäri vuorokauden myös viikonloppuisin. Niiden päivärivi kattaa
UTC-vuorokauden, joten odotettu päätöskurssipäivä on viimeisin *päättynyt*
UTC-päivä, viikonloput mukaan lukien, eikä klo 19 -rajaa käytetä. Yahoon
kryptojen päivähistoriasta puuttuu toisinaan kokonainen päivä, vaikka
tuntidata on olemassa (havaittu 14.11.2026). Silloin päätöskurssiksi
talletetaan UTC-päivän viimeinen tuntikurssi (klo 23–24 UTC; mitattu ero
päiväriviin enintään noin 0,2 %), ja ohjelma kertoo siitä varoituksella.
Jos Yahoo täydentää päivärivin myöhemmin, limittäinen haku korvaa arvon
sillä. Päivän
muutos mitataan kryptoille liukuvasti 24 tunnin takaisesta kurssista, ja
hinnat näytetään viidellä merkitsevällä numerolla. Kryptojen viikonloppurivit
eivät siirrä *päätöskurssit*-päivää eivätkä päivän muutoksen
kaupankäyntipäivää, jos salkussa on myös pörssissä noteerattuja
arvopapereita.

**Päivänsisäiset kurssit.** Käynnistyksessä, `F5`:llä ja ikkunan ollessa auki
15 minuutin välein (arkisin klo 9.00–23.45) haetaan Yahoosta pörssin
viimeisin kurssi kellonaikoineen (enintään 15 sekunnin haku). Niitä
pidetään vain muistissa eikä koskaan talleteta päätöskursseiksi: ne
vaikuttavat omistusten nykyarvoon ja päivän muutokseen, eivät historiaan.
Kurssin aika näkyy Kurssi-sarakkeen työkaluvihjeessä.

Suljettujen positioiden kursseja ei päivitetä sen jälkeen kun välimuisti
ulottuu luopumispäivään asti. Pyhäpäivät tunnistetaan siitä, että haku on jo
yritetty samalle odotetulle päivälle (`meta`-taulu tietokannassa) — ilman
tätä ohjelma yrittäisi turhaan hakea pyhäpäivän kurssia joka käynnistyksellä.

Sama "jo yritetty" -merkintä syntyy myös silloin kun pörssi oli auki mutta
Yahoo ei ollut vielä julkaissut juuri kyseisen osakkeen kurssia — nämä kaksi
tilannetta eivät erotu toisistaan. **`F5` / `Päivitä kurssit` ohittaa tämän
eston** ja yrittää uudestaan, koska käyttäjän eksplisiittinen pyyntö on eri
asia kuin ohjelman oma automaattinen käynnistyshaku. Yahoo on lisäksi
havaittu palauttavan tuoreemman kurssin *kapealle* aikavälikyselylle kuin
samalle päivälle laajemman haun sisällä — jos tavallinen (laaja) haku ei tuo
odotettua päivää, ohjelma yrittää vielä kertaalleen suppealla haulla ennen
luovuttamista.

Raja on jyrkkä: kysely täytyy rajata **tasan odotettuun päivään**. Mitattu
6.11.2026 Helsingin osakkeilla, joilta 5.11. päätöskurssi puuttui — kolmen
ja kahden päivän kysely palautti kaikilla `NaN`, tasan yhden päivän kysely
oikean päätöskurssin. Kolmen päivän ikkuna on enää vararatkaisu siltä
varalta, ettei yhden päivän kysely tuota riviä lainkaan. Suppea haku
kirjoitetaan laajan haun rivien *lisäksi*, ei tilalle, joten kehityshistoria
tulee edelleen laajasta hausta eikä sarjaan jää aukkoja.

Raja-aikaa ja taaksepäin-haun pituutta (`refresh_overlap_days`) voi muuttaa
tiedostosta `data/settings.json`.

**Yahoon kurssit sellaisinaan.** Taaksepäin-haku korvaa talletetut
päätöskurssit Yahoon uusimmilla arvoilla — myös silloin, kun Yahoo on
muuttanut niitä jälkikäteen. Yahoon päivähistoriassa on havaittu (11/2026)
muutaman peräkkäisen päivän päätöskursseja kerrottuina yhdellä kertoimella
(esim. kertoimella ×0,97 noin viikon ajan). Ohjelma ei yritä
tunnistaa eikä korjata tällaisia: luvut seuraavat Yahoota, ja väärä kurssi
korjaantuu vain, jos Yahoo korjaa sen taaksepäin-haun (`refresh_overlap_days`)
kattamana aikana. Pohjoismaisilla osakkeilla pörssin kurssi korvaa Yahoon
kurssin (ks. alla).

**Pörssin päätöskurssit (Nasdaq Nordic).** Yahoon päivähistoriasta on
havaittu (2026) kokonaisia päiviä, joilta pörssin päätöskurssi puuttuu ja
tilalla on jatkuvan kaupankäynnin viimeinen kauppa (esim. pörssi 12,24,
Yahoo 12,14). Helsingin, Tukholman ja Kööpenhaminan osakkeiden
(`.HE`, `.ST`, `.CO`) uusimmat päätöskurssit haetaan siksi Yahoon jälkeen
myös Nasdaq Nordicista, ja pörssin kurssi voittaa. Pörssin rivit merkitään
tietokantaan (`prices.source = nasdaq`), eikä Yahoon myöhempi
taaksepäin-haku kirjoita niiden päälle. Osake etsitään Nasdaqista
ISIN-tunnuksella ja, jos ISIN on vaihtunut, Yahoo-tunnuksen lyhenteellä
(löydetty kirjan tunnus muistetaan `meta`-taulussa).

Nasdaq oikaisee vanhaa historiaansa yhtiötapahtumilla (esim. Keskon
merkintäoikeusanti 6.11.2026: aiemmat kurssit × 0,9731), joten vanhoja
päiviä ei kirjoiteta sen pohjalta. Haku kattaa vain viime päivät, ja
*ankkuripäivä* (uusin pörssistä jo talletettu päivä, muuten haun vanhin
talletettu päivä) ratkaisee: jos Nasdaq antaa sille saman kurssin kuin
kannassa on (±0,1 %), välissä ei ole oikaisua, ja ankkurista eteenpäin
talletetaan pörssin kurssit. Muuten talletetaan vain uusin päivä, joka on
yhtiötapahtuman jälkeen ja siksi toteutunut. Jos Nasdaq ei vastaa,
päätöskurssit tulevat Yahoosta ja ohjelma varoittaa.

**Toteutuneet kurssit ja splitit.** Tietokannassa on *toteutuneet*
päätöskurssit: kurssi, jolla osakkeella sinä päivänä käytiin kauppaa, ja
joka täsmää sen päivän kappalemäärään. Yahoo jakaa splittiä edeltävät
päätöskurssit splitin suhteella, joten haun splittiä edeltävät rivit
kerrotaan ennen tallennusta takaisin toteutuneiksi. Splitti hyväksytään vain,
jos se näkyy kurssissa (Yahoon sarja on jatkuva splitin yli); väärin merkitty
jako (esim. splitiksi merkitty lunastusjako) jätetään soveltamatta. Uusi
splitti ei muuta jo talletettuja rivejä, joten historiaa ei tarvitse hakea
uudelleen. Vanha kanta, jossa oli Yahoon splittioikaistuja kursseja,
muunnetaan kerran käynnistyksessä (varmuuskopio
`data/salkku.db.ennen-toteutuneita-kursseja`).

Kun hakua tarvitaan, tunnukset haetaan **rinnakkain (8 säikeellä)**, ei
peräkkäin — haku on I/O-sidonnaista, joten tämä nopeuttaa monen tunnuksen
päivitystä moninkertaisesti (mitattu: ~9x 20 tunnuksella).

### Rahastojen arvo Nordnetista

Yahoon Morningstar-rahastotunnukset (`0P…`) saavat päivän arvon usein päivien
viiveellä, kun Nordnet näyttää sen jo seuraavana aamuna. Siksi omistetuille
rahastoille haetaan Yahoon jälkeen viimeisin arvo **Nordnetin julkisesta
rahastohausta** (sama jota nordnet.fi käyttää, ei kirjautumista):

* Nordnet antaa vain *viimeisimmän* arvon ja sen päivän, ei historiaa —
  historia tulee edelleen Yahoosta, ja Nordnet täydentää sarjan kärjen.
* Arvo kirjoitetaan vain, jos se on uudempi kuin Yahoon viimeisin. Kun Yahoo
  myöhemmin saa saman päivän, Yahoon arvo korvaa Nordnetin.
* Rivi hyväksytään vain, jos ISIN ja valuutta täsmäävät.
* Puuttuvaa arvoa yritetään uudelleen, kun edellisestä yrityksestä on kulunut
  30 minuuttia (puoliltapäivin jälkeen 3 tuntia) — rahastot julkaisevat
  arvonsa usein yöllä tai aamulla, joten illan haku ei estä aamun
  käynnistystä hakemasta uutta arvoa. Saman päivän arvoa (illalla raja-ajan
  jälkeen) yritetään vain kerran, koska se julkaistaan aikaisintaan yöllä.
  Odotettu päivä on rahastokohtainen kuten Yahoo-haussa. Rahastoa, jota
  Nordnetissa ei ole, yritetään kerran per odotettu päätöskurssipäivä. `F5`
  hakee aina.

Nordnet antaa hinnan kahdella desimaalilla, joten ero Yahoon arvoon voi olla
enintään 0,005 €/osuus. Tarkistus 20.10.2026: euromääräisten rahastojen
Nordnet-arvo täsmäsi Yahoon edelliseen arvoon Nordnetin oman päivämuutoksen
kautta, ja oma pääoma täsmäsi Nordnetin lukuun muutaman sentin
tarkkuudella. Huom: Nordnet.fi laskee kruunumääräisen rahaston päivämuutoksen
euroissa, joten se ei täsmää kruunuarvoihin suoraan.

### Tulevien osinkojen haku

Osinkosivun *Tuleva*-sarake tarvitsee eteenpäin katsovaa tietoa, jota
päätöskurssihaku ei tuo: `Ticker.history()` on rakenteeltaan puhtaasti
historiallinen. Se haetaan siksi omalla reitillään Yahoon `Ticker.info`
-kentistä, mutta **vain nykyisille avoimille positioille** ja **enintään kerran
per odotettu päätöskurssipäivä** — samalla klo 19 -säännöllä kuin kurssit, joten
viikonloppuisin hakua ei tehdä lainkaan. Osinkoennuste muuttuu vain kun yhtiö
tiedottaa, eli pörssipäivinä.

`Ticker.info` on tunnetusti epävakaampi ja dokumentoimattomampi kuin
`history()`, joten haku on kirjoitettu kestämään puutteellista dataa. Erityisesti:
jos haku epäonnistuu verkkovirheeseen, **edellistä onnistunutta tulosta ei
ylikirjoiteta** — muuten yksi ohimenevä timeout nollaisi Tuleva-sarakkeen.
Jos Yahoo taas vastaa normaalisti mutta ilman osinkokenttiä, tyhjä tulos
kirjataan, jottei samaa tunnusta yritetä uudestaan joka käynnistyksellä. Sama
kahtiajako on kurssihaussa.

## Tunnuskartta

`data/instruments.json` kertoo mikä Yahoo-tunnus vastaa mitäkin ISIN-koodia.
Tiedosto luodaan automaattisesti ja siihen lisätään rivi jokaisesta uudesta
instrumentista. Kun tunnus puuttuu, hinta johdetaan omista kauppahinnoista —
tällainen rivi on merkitty taulukkoon `≈`-merkillä. Samoin käy, jos tunnuksen
kurssisarja on katkennut (esim. tunnus poistunut Yahoosta) ja oma kauppa on
yli viikon uudempi kuin viimeisin markkinakurssi: tuoreempi kauppahinta
voittaa, kunnes sarja jatkuu.

Rivin vapaaehtoinen kenttä `"dividends_with": "<ISIN>"` näyttää instrumentin
osingot osinkonäkymissä toisen instrumentin rivillä (esim. omana ISIN-koodinaan
kirjattu bonusosake saman yhtiön tavallisen osakkeen rivillä). Omistukset ja
allokaatio pitävät instrumentit erillään.

### Hintalähteen automaattinen haku

Tuonnissa automaattisesti lisätylle omistukselle (huomautus *Lisätty
automaattisesti*) etsitään hintalähde latauksen yhteydessä, kerran per
odotettu päätöskurssipäivä (`F5` yrittää aina). Verkkovirheeseen kaatunut
haku ei kuluta päivän yritystä, vaan seuraava lataus yrittää uudelleen.
yfinance palauttaa verkkovirheessä tyhjän vastauksen kuin tunnusta ei olisi,
joten tyhjä vastaus uskotaan vasta, kun koehaku (`^GSPC`) saa Yahoosta dataa:

1. **Yahoo ISIN-tunnuksella.** Ehdokas hyväksytään vain, jos valuutta täsmää
   ja *jokainen* (enintään viisi viimeisintä) kauppahinta osuu kauppapäivän
   oikaisemattoman alimman ja ylimmän kurssin väliin (0,2 % väljyys).
   Rahastolla alin = ylin = päivän arvo, joten sille vaaditaan tarkka
   täsmäys. Listautumisannin merkintä (kauppa ennen Yahoon ensimmäistä
   kurssiriviä) ohitetaan, mutta vähintään yhden kaupan on tultava
   tarkistetuksi.
2. **Muuten Nordnet**, jos Nordnetin rahastohaku löytää ISINin samalla
   valuutalla: lähde `nordnet` (tunnus `NORDNET:<ISIN>`). Arvo haetaan
   päivittäin siitä eteenpäin; sitä ennen käytetään omia kauppahintoja.
   Yahoo-hakua jatketaan, ja kun se onnistuu, instrumentti siirtyy Yahooon
   täyden historian vuoksi.
3. Muuten hinta johdetaan kauppahinnoista kuten ennenkin.

Sääntö testattiin joukolla instrumentteja, joiden tunnus oli varmistettu
käsin: suurin osa sai täsmälleen saman tunnuksen, osa saman ETF:n toisen
euronoteerauksen, osa ei mitään, eikä **yksikään väärää**. Hylätyiksi jäävät
tyypillisesti osakkeet,
joille Yahoon ISIN-haku palauttaa vain toisen pörssin noteerauksen (Nordea →
vain `NDA-SE.ST`, kruunuissa) tai joiden vanhaa historiaa Yahoo on oikaissut
yhtiötapahtumalla. Niille tunnus annetaan käsin. Käsin muokattuun riviin
(huomautus muuttunut) automaattinen haku ei koske.

### Erikoistapaukset

* **Nordnetin omat indeksirahastot** löytyvät Yahoosta Morningstar-pohjaisella
  `0P…`-tunnuksella (esim. Nordnet Suomi Indeksi = `0P000134K9.F`), vaikka
  niillä ei ole tavallista pörssitunnusta. Kurssit täsmäävät kauppahintoihin.
  Varo samannimisiä: `0P0001RMV0.F` on *Maailma Indeksi 125*, ei *Maailma
  Indeksi* (`0P0001K6NI.F`) — hinnat eroavat ~28 %.
* **Turbowarrantit ja muut Nordnetin johdannaiset** (`MINI L …`, `T LONG …`)
  eivät ole Yahoossa; niiden arvo tulee omista kaupoista.

Uutta tunnusta lisättäessä se tarkistetaan aina omia kauppahintoja vasten
ennen kuin se kirjataan tiedostoon: väärä tunnus ei kaadu vaan tuottaa
uskottavan näköisen väärän luvun. Jos suhde ei asetu ykköseen useammalla
kaupalla, instrumentti jätetään johdetuksi.

## Rakenne

```
main.py                 käynnistys
salkku/
  cli.py                komentoriviargumentit, tekstiraportti
  config.py             polut, asetukset ja vertailuindeksit
  instance.py           vain yksi ikkuna kerrallaan samalla datakansiolla
  models.py             tietomallit (Transaction, Position, Holding, DaySnapshot)
  kinds.py              instrumenttilajit (krypto, rahasto)
  weekdays.py           arkipäivät
  format.py             lukujen muotoilu (ei Qt-riippuvuutta)
  # tapahtumat
  nordnet.py            UTF-16-viennin luku ja tapahtumien luokittelu
  importdir.py          tuontikansio data/import/
  journal.py            omat käsin syötetyt tapahtumat
  storage.py            JSON-tiedostojen atominen kirjoitus ja varmuuskopio
  instruments.py        ISIN -> Yahoo-tunnus
  autoticker.py         uuden instrumentin hintalähteen automaattinen haku
  # kurssit
  pricestore.py         SQLite-välimuisti
  splits.py             splitit ja toteutuneet kurssit
  marks.py              hakuyritysten merkinnät (kerran per päivä)
  targets.py            mitä lataus hakee
  background.py         taustasäikeet verkkohauille
  yahoo.py              Yahoo-pyyntöjen yhteinen katto
  market.py             yfinance-haku, klo 19 -sääntö ja kryptojen UTC-päivä
  nasdaq.py             pörssin päätöskurssit ja OMXH25 GI Nasdaq Nordicista
  live.py               päivänsisäiset kurssit (vain muistissa)
  nordnet_funds.py      rahastojen viimeisin arvo Nordnetin rahastohausta
  fund_navs.py          rahastoarvojen haun ajoitus ja tallennus
  fundamentals.py       yhtiön tunnusluvut Yahoosta (kerran päivässä)
  forward_dividends.py  tulevat osingot Yahoosta
  # laskenta (ilman Qt:ta)
  prices.py             kurssi päivälle: markkina, omat kauppahinnat, valuutat
  ledger.py             kirjanpito: FIFO-erät, kassa, vaihdot, siirrot
  engine.py             aikasarja (TWR), päivän muutos, salkun tila
  performance.py        jaksotuotot, XIRR
  series.py             kehityskaavion sarjalaskenta
  benchmarks.py         vertailuindeksien tuotot
  holding.py            omistusnäkymän luvut
  dividends.py          osinkohistoria ja -arvio
  summary.py            Yhteenvedon tuoton erittely
  service.py            palvelukerros, jota UI käyttää
  sample.py             keksitty esimerkkisalkku (kokeilu ja testit)
  ui/                   PySide6-käyttöliittymä
tests/                  pytest: invariantit ja täsmäytys (apurit fakes.py)
data/                   oma data (ei versionhallinnassa): asetukset,
                        tunnuskartta, omat kirjaukset, viennit, välimuisti
```

Kerrokset eivät tunne toisiaan ylöspäin: `engine` ei tiedä Qt:sta mitään ja
`nordnet` ei tiedä hinnoista. Uusi tietolähde (toinen välittäjä, toinen
kurssilähde) lisätään toteuttamalla vastaava moduuli ja kytkemällä se
`service.py`:hyn.

`series.py` on erillään käyttöliittymästä nimenomaan siksi, että kaavion luvut
on voitava testata samaa dataa vasten kuin Tuottojaksot-taulukon luvut. Ne ovat
kaksi eri koodipolkua samaan kysymykseen, ja niiden hiljainen eriytyminen on
ollut tämän ohjelman toistuvin virhelähde.

## Testit

```bash
python -m pytest
```

Testit eivät lukitse euromääriä — ne muuttuvat joka päivä kurssien mukana.
Ne lukitsevat kolme asiaa:

* **Perussäännöt** synteettisellä datalla, jonka oikean vastauksen voi laskea
  päässä: hankinta-arvo kuluineen, realisoitunut tulos FIFO-erää vastaan
  (mukaan lukien invariantti "erien kappalemäärä = position kappalemäärä"),
  se ettei talletus näy TWR:ssä, merkintävarauksen käsittely.
* **Invariantit** kokonaisella salkulla, ennen kaikkea
  `Tuotto € = Pääoma lopussa − (Pääoma alussa + Nettotalletukset)`
  jokaisella jaksolla.
* **Yhtäpitävyys**: KPI-kortti, Tuottojaksot-taulukko ja Kehitys-kaavio
  antavat saman vastauksen samaan kysymykseen jokaisella jaksolla ja
  mittarilla.

Kokonaista salkkua koskevat testit ajetaan oletuksena keksittyä
esimerkkisalkkua vasten väliaikaisessa kansiossa, joten ne eivät koskaan koske
omaan `data/`-kansioosi. Saman testisarjan voi ajaa omaa salkkua vasten:

```powershell
$env:SALKKU_DATA_DIR = "data"; python -m pytest
```

Tämä on hyvä tapa varmistaa muutoksen jälkeen, että invariantit pätevät myös
oikealla, monimutkaisemmalla historialla. Kurssiriippuvaisia euromääriä ei
lukita kummassakaan tapauksessa.

## Oma data ja yksityisyys

Tapahtumavienti sisältää kaikki kauppasi, talletuksesi ja saldosi sekä
salkkusi numeron. Siksi `data/`-kansio ja juuren `*.csv`-tiedostot on
jätetty versionhallinnan ulkopuolelle (`.gitignore`). **Älä lisää niitä
repoon** — et edes poistaaksesi myöhemmin, sillä git-historia säilyttää ne.
Jos haluat versioida oman datasi, pidä se erillisessä yksityisessä repossa.

Ohjelma ei lähetä tapahtumatietojasi minnekään. Verkkoon lähtevät vain
kurssikyselyt (Yahoo-tunnus tai ISIN).

## Tietolähteet

| Lähde | Mihin | Huom. |
| --- | --- | --- |
| Yahoo Finance ([yfinance](https://github.com/ranaroussi/yfinance)) | päätöskurssit, päivänsisäiset kurssit, splitit, osingot ja tulevat osingot, valuuttakurssit, yhtiön tunnusluvut | epävirallinen rajapinta; Yahoon ehdot rajaavat datan henkilökohtaiseen käyttöön |
| Nordnetin rahastohaku (nordnet.fi) | rahastojen tuorein arvo | julkinen mutta dokumentoimaton, voi muuttua ilman varoitusta |
| Nasdaq Nordic (api.nasdaq.com) | pohjoismaisten osakkeiden uusimmat päätöskurssit, OMXH25 GI -indeksin historia | julkinen mutta dokumentoimaton |

Kirjautumista tai tunnuksia ei tarvita. Jos jokin lähde muuttuu, ohjelma
varoittaa ja käyttää välimuistia tai omia kauppahintoja.

## Riippuvuudet ja lisenssit

| Kirjasto | Mihin | Lisenssi |
| --- | --- | --- |
| [PySide6](https://doc.qt.io/qtforpython-6/) (Qt for Python): QtCore, QtGui, QtWidgets | käyttöliittymä | LGPLv3 (tai GPLv2/GPLv3) |
| Qt Charts (`PySide6.QtCharts`) | Kehitys-kaavio ja allokaatio | GPLv3 (avoimen lähdekoodin versiona ei LGPL:ää) |
| [yfinance](https://github.com/ranaroussi/yfinance) | kurssihaku | Apache 2.0 |
| [requests](https://requests.readthedocs.io/) | Nordnetin ja Nasdaqin haut | Apache 2.0 |

Salkun oma koodi on MIT-lisensoitu (ks. [*Lisenssi*](#lisenssi)). Repo ei jaa Qt:ta
itseään, vaan jokainen asentaa sen `pip`illä, joten ohjelman käyttö ja
lähdekoodin jakaminen eivät tuo Qt:n osalta lisävelvoitteita.

**Paketoitu ohjelma on eri asia.** Jos joku jakaa ohjelman valmiiksi
paketoituna Qt:n kanssa (esim. PyInstallerilla tehty `.exe`), Qt Charts tekee
kokonaisuudesta GPLv3:n alaisen: mukaan on liitettävä lisenssitekstit ja
lähdekoodi on pidettävä saatavilla. MIT on yhteensopiva GPLv3:n kanssa, joten
tämä onnistuu avoimena. Suljettu kaupallinen jakelu vaatisi Qt:n kaupallisen
lisenssin.

## Jatkokehitys omassa kopiossa

En kehitä ohjelmaa enää, eikä tähän repoon oteta muutoksia. Omaa kopiota
kehittäessä kannattaa noudattaa samoja periaatteita kuin tähänkin asti — ks.
`CONTRIBUTING.md`. Tärkein periaate: sama kysymys saa saman vastauksen
riippumatta siitä, mistä näkymästä sitä kysytään, ja jokainen
laskentakorjaus saa testin, joka kaatuu ilman korjausta.

## Lisenssi

MIT — ks. `LICENSE`. Ohjelma toimitetaan sellaisenaan ilman takuita;
tekijä ei vastaa sen laskemien lukujen oikeellisuudesta.

## Jatkokehitysideoita

* Useampi salkku / tili rinnakkain (tapahtumissa on jo `Salkku`-sarake)
* Osinkokalenteri: milloin arvioidut osingot osuvat kalenteriin
* Veroraportti luovutusvoitoista — FIFO-erät ovat jo olemassa
  (`Position.lots`), joten erittely on lähinnä ulosajon kirjoittamista
* Indeksidatan sisäisten aukkojen havaitseminen ja paikkaus
* Kaavion vienti kuvaksi, salkun tilannekuvan vienti CSV:ksi
* Muiden välittäjien viennit (uusi moduuli `nordnet.py`:n rinnalle)
* Englanninkielinen käyttöliittymä
