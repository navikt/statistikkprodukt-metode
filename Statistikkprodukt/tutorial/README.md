# Hvordan benytte verktøyet

Denne siden beskriver hvordan du tar i bruk `statistikkprodukt`-verktøyet for å lage smale aggregater.

Forbehold: 

- Tutorialen baseres på kjøring i KNAST,
- Oracle database med eierskjema tilgang.
- Verktøyet kan benyttes med kun csv-filer, men for full utnyttelse må man kunne lese/skrive til Oracle.

<br><br>

## Oppsett

1. Åpne brannmur for utvalgte adresser i Knast:  
Legg inn følgende brannmurregler på https://data.ansatt.nav.no/user/knast, ved å klikke på "Internett" og så "Legg til" ved "Tidsbegrensede åpninger". Velg "Koderepository" som type og 4 timer som varighet.

- packagemanager.posit.co/*
- rspm-sync.rstudio.com/bin/*
- codeload.github.com/navikt/statistikkprodukt-metode/*
- raw.githubusercontent.com/navikt/statistikkprodukt-metode/*

<br><br>

2. I terminalen i Knast:  
Autentisere deg for å kunne nedlaste python pakker:
```shell
gcloud auth login
# gjerne kjør "clear" for å fjerne den genererte secreten
# pypi-auth må kjøres en gang i timen. Dataplattform jobber med en enklere løsning.
pypi-auth 
```

<br><br>

3. Installer `statistikkprodukt` fra github med uv:  
```shell
# legg til @branch eller @tag for å velge versjon
uv tool install git+https://github.com/navikt/statistikkprodukt-metode
```

<br><br>

4.1 Verktøyet skal nå være tilgjengelig overalt i KNAST. Du kan teste at den fungerer ved å kjøre:  
```shell
statistikkprodukt --help
```

<br><br>

4.2 Du kan utforske alle kommandoene som er tilgjengelige ved å kjøre:  
```shell
# Bygge smale aggregater
statistikkprodukt last --help
# Sjekk om konfigurasjonsfilen er korrekt
statistikkprodukt konfig --help
# Oppdater statistikkprodukt og R-avhengigheter til nyeste versjon
statistikkprodukt oppdater --help
# Opprett tabeller i databasen
statistikkprodukt skjema opprett --help
```

<br><br>

5. Installer R-pakkene (algoritmen som kjører prikkemetoden):  
```shell
statistikkprodukt oppdater
```

På spørsmålet "Would you like to create a personal library" skal du svare "Yes", og "Y" på "Do you want to continue".  
Ved suksess vil de siste få linjene inneholde `R-pakker installert og funksjonstest fullført.`.  
Om dette feiler, sjekk feilmeldingene. Ved behov kontakt teamet for bistand.

<br><br>

6.1 Tilrettelegg konfigurasjons-filen:  
Følg malen for oppsett av database-konfigurasjon og liste med smale aggregat. Se tutorial/konfigurasjon.yml  

<br><br>

6.2 Tilrettelegg sql-filen for det smale aggregatet:  
Følg navnestandarden for smalt aggregat og sett opp en optimalisert SQL-spørring for det smale aggregatet. Dette innebærer å gjennomføre aggregeringer for eks, for å redusere størrelsen på data som sendes inn i verktøyet. Se tutorial/aggregater/..sql som eksempel  

<br><br>

6.3 Tilrettelegg metadata-yaml-filen for det smale aggregatet:  
Følg malen for yaml-filen og fyll inn feltene som er påkrevd, og avgjør om du vil fylle ut de som er valgfrie. De valgfri kan evt kommenteres bort. Se tutorial/aggregater/..yml  

<br><br>

7. Valider filene fra punkt 6:  
Kjør en sjekk for å få tilbakemelding på om noe er feil i oppsettet.

```sh
statistikkprodukt konfig sjekk --konfig-fil konfigurasjon.yml

# For eksempler med test-ID-er
statistikkprodukt konfig sjekk --konfig-fil konfigurasjon.yml --ingen-id-validering
```

<br><br>

8. Opprett tabeller i databasen (hvis csv ikke benyttes):    
Opprett logg, resultat- og metadatatabellene (se [Databaseskjema](#databaseskjema) for detaljer).

```shell
cd Statistikkprodukt/tutorial
statistikkprodukt skjema opprett --konfig-fil konfigurasjon.yml --ingen-id-validering --db
```

<br><br>

9. Kjør opp smalt aggregat (last) fra databasen til databasen:
   
```shell
statistikkprodukt last --konfig-fil konfigurasjon.yml --ingen-id-validering
```

Som standard skrives alle smale aggregater listet i konfigurasjons-filen. Vil man kun kjøre enkelte kan disse utvelges med navn:
```shell
statistikkprodukt last ost_ga_befolkning_mnd_alder ost_ga_befolkning_mnd_kjonn
```

Ønsker man å kjøre til csv, kan man benytte:  
```shell
statistikkprodukt last --konfig-fil konfigurasjon.yml --ingen-id-validering --maal=csv
```

CSV filene i `data_ut` overskrives. Du kan slette dem for å verifisere at data kommer inn det.  

<br><br>

10. Sjekk resultatene i Oracle:  
Tabellene som opprettes vil ha prefiks "ost_" og suffiks "_prepub", "_meta", "_kontroll". Tabellen "ost_logg" vil lages første gangen smale aggregater opprettes i databasen, og hver kjøring vil logges her.

```sql
select * from ost_ga_befolkning_mnd_alder_kontroll;
-- ... og andre ost tabeller
```

<br><br>

# Konfigurasjonsmuligheter

- `--ingen-id-validering` tillater bruk av test-ID-er (00000–09999) som ikke finnes i registeret.
- `--dry-run` viser planlagte endringer uten å modifisere data.
- `--kilde`/`--maal` er enten `db` (default) eller `csv`
- `--kilde-mappe`/`--maal-mappe` angir mappene for CSV-filer (default: `data_inn` og `data_ut`)
- `--log-level=DEBUG` for å se mer detaljer om hva som skjer.
- `--period/-p` for å begrense til én periode uansett inkrementell strategi. Kan brukes flere ganger.
- `--full-relast` sletter alle eksisterende data og laster alle kildens rader på nytt.

Perioder i `--period/-p` og i CSV-/Oracle-data må være år (`2025`), måned
(`2025M01`–`2025M12`) eller kvartal (`2025K1`–`2025K4`).

Man har følgende muligheter i verktøyet:
- Skrive fra Oracle til Oracle, normal ETL.
- Skrive fra CSV-filer til CSV-filer, uten Oracle-tilkobling, blant annet for testing.
- Skrive fra Oracle til CSV-filer, blant annet for testing.
- Skrive fra CSV-filer til Oracle, for eventuell manuell overstyring.

## Muligheter

`--konfig-fil` kan erstattes med miljøvariabelen `STATISTIKKPRODUKT_AGGREGAT_CONFIG`.  

Gyldig konfigurasjon gir avslutningskode `0`; konfigurasjonsfeil gir `2`.  

Uten `--db` vises bare DDL.  

# Eksempel IKKE FERDIG

## Last ned eksempel koden

Lag en ny mappe, for eksempel:
```shell
mkdir -p ~/code/statistikkprodukt-eksempel
cd ~/code/statistikkprodukt-eksempel
```

Last ned eksempelet fra github. 
```shell
curl -sL https://github.com/navikt/statistikkprodukt-metode/archive/main.tar.gz \
  | tar -xz --strip-components=3 "statistikkprodukt-metode-main/Statistikkprodukt/tutorial"
```

Du skal nå se følgende mapper og filter:
```
# Definisjon av smale aggregater
aggregater/
# Test data som brukes i eksempelet
data_inn/
# Resultatene som skrives ut av eksempelet ved å bruke 'statistikkprodukt last'
data_ut/
# Hovedkonfigurasjonfil som forteller om tilkobling og hvilke aggregater som skal kjøres
konfigurasjon.yml
```

> [!WARNING]
> Legg `*.csv` inn i din `.gitignore`-fil og benytt `git add -f min_fil.csv`, for å unngå å sjekke inn
> csv filer med produksjonsdata ved et uhell.

Kjør eksempelet først, som ikke bruker databasen (se [kjør mot databasen](#kjør-mot-databasen)). Eksempelet leser to CSV-filer fra `tutorial` og skriver resultatene til `tutorial`:

```sh
statistikkprodukt last \
  --konfig-fil konfigurasjon.yml \
  --ingen-id-validering \
  --kilde=csv \
  --maal=csv
```


## Kjør mot databasen

Kjør `tutorial` i Oracle for å opprette en test obt tabell.

Modifiser `tutorial` med riktig databaseprofil:
```yaml
version: 1
connection:
  host: oracle.example.no
  port: 1521
  service: my_service
  user: my_user[my_schema]
  password: terminal://
```
