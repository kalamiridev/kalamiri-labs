# Hrvatska – ePoslovanje eRačuni (Fiskalizacija 2.0)

Slanje i primanje eRačuna iz Odoo-a 19 putem informacijskog posrednika
[ePoslovanje.hr](https://eposlovanje.hr), s fiskalizacijom i eIzvještavanjem.

Radite kao i dosad u Odoo-u: potvrdite račun i kliknite **Pošalji**. Modul sam odabere
ono što zakon traži za tog kupca, pošalje račun i prati što je odgovorila Porezna uprava.

---

## Što modul radi

| Vi u Odoo-u | Modul |
|---|---|
| Pošaljete račun ili odobrenje hrvatskoj tvrtki | Pošalje ga kao eRačun, a ako kupac ne prima eRačune, fiskalizira ga bez eRačuna (IR) |
| Evidentirate uplatu kupca | Prijavi naplatu Poreznoj, a ako uplatu kasnije uklonite, ispravi prijavu |
| Ništa | Svakih 30 minuta preuzme ulazne eRačune i statuse izlaznih |
| Otvorite ulazni eRačun | Napravi račun dobavljača ili odbije eRačun i prijavi odbijanje |

Modul pokriva **samo B2B** (Fiskalizacija 2.0): račune tvrtkama i obrtnicima. Računi
građanima (B2C, Fiskalizacija 1.0 s JIR-om i ZKI-jem) **nisu** uključeni.

## Prije početka

- **Odoo 19** (Community ili Enterprise) s hrvatskom lokalizacijom i modulom **`l10n_hr_edi`**.
- **Korisnički račun na ePoslovanje.hr** i njegov **API ključ**. Za testiranje otvorite
  besplatan račun na [test.eposlovanje.hr](https://test.eposlovanje.hr/client/register).
- Vaša tvrtka u Odoo-u ima **OIB** (PDV broj `HR…`), adresu i **e-poštu**.
- **Numeracija računa prema vašem internom aktu:** oznake poslovnog prostora i naplatnog
  uređaja upisuju se na dnevnik prodaje, kako traži `l10n_hr_edi`. Modul radi s bilo kojim
  dnevnikom i nizom. Ako B2B i B2C računi imaju zasebne nizove, koristite zasebne dnevnike.

- **Već ste ove godine izdavali račune izvan Odoo-a** (npr. u webu ePoslovanja)? Prvi račun u
  Odoo-u mora nastaviti isti niz. Prije potvrde upišite mu sljedeći broj u punom obliku dnevnika
  (npr. `INV-2026-0008/PP1/1` ako je zadnji bio `7/PP1/1`); Odoo dalje broji sam.

## Postavljanje

Postavke može mijenjati samo administrator.

1. **Instalirajte modul**: u *Aplikacijama* potražite „ePoslovanje“.
2. U **Postavke > Računovodstvo**, odjeljak **ePoslovanje eRačuni**, uključite modul:
   - **ePoslovanje okruženje:** prvo *Test*, a *Produkcija* kad ste spremni.
   - **ePoslovanje API ključ:** iz vašeg računa na ePoslovanju. Ključ za test i produkciju
     nije isti.
   - Kliknite **Provjeri vezu**. Zelena poruka znači da veza radi. Žuta poruka javlja da je
     automatska fiskalizacija isključena i što napraviti (korak 3).
3. **Automatska fiskalizacija** uključuje se u ePoslovanju, ne u Odoo-u: prijavite se na
   ePoslovanje.hr i u postavkama svog računa uključite automatsku fiskalizaciju izlaznih i
   ulaznih računa, zatim ponovno kliknite **Provjeri vezu**. Ako ostane isključena, Odoo sam
   zatraži fiskalizaciju pri sinkronizaciji, a izlaznih eRačuna tek kad su dostavljeni.
4. Odaberite **Knjigovodstvo**:
   - **Interno (u Odoo-u):** svaki novi ulazni eRačun postaje nacrt računa dobavljača, a
     naplata fiskaliziranih računa prijavljuje se jednom dnevno (i odmah gumbom
     **Prijavi naplatu**). Ulazne eRačune možete odbiti.
   - **Vanjsko knjigovodstvo:** ulazne račune, naplatu i odbijanja vodi knjigovodstveni
     servis. Odoo te radnje skriva i blokira, da se ništa ne prijavi dvaput.
5. **Priloži PDF računa u eRačun:** uključeno je, pa kupac vidi vaš izgled računa.
6. **Kupci:** hrvatske tvrtke i obrti moraju biti kontakti tipa **Tvrtka**, s OIB-om u
   polju **PDV** (`HR12345678901`).
7. **Korisnici koji izdaju račune:** svaki mora imati svoj **Osobni OIB** na svom
   kontaktu. To je operater koji se ispisuje na računu.
8. **Jedinice mjere** koje ste sami napravili: upišite **UN/ECE kod (eRačun)**, npr. `H87`
   komad, `MON` mjesec, `LS` paušal, `HUR` sat.
9. U okruženju *Test* pošaljite probni račun sami sebi, provjerite ga, a zatim prebacite
   na *Produkciju*.

## Svakodnevni rad

### Izdavanje računa

Potvrdite račun i kliknite **Pošalji**. Ispravne opcije su već označene.

| Kupac | Označeno u *Pošalji* | Što se dogodi |
|---|---|---|
| Hrvatska tvrtka koja prima eRačune (AMS) | *putem ePoslovanja* | Pošalje se kao eRačun i fiskalizira |
| Hrvatska tvrtka koja **ne** prima eRačune | *putem ePoslovanja* + *e-poštom* | Fiskalizira se bez eRačuna (IR) i pošalje kupcu e-poštom |
| Građanin (kontakt tipa *Osoba*) | *e-poštom* | ePoslovanje se ne nudi (B2C, Fiskalizacija 1.0) |
| Strani kupac | *e-poštom* | ePoslovanje se ne nudi |

- **E-mail kupcu sadrži samo PDF.** XML eRačuna ide kupcu preko ePoslovanja; isti XML u e-mailu
  bio bi suvišan, a kupac koji ga uveze imao bi račun dvaput. XML ostaje na računu u Odoo-u.
- Kvačica *putem ePoslovanja* prikazuje se samo kad se može koristiti (hrvatska tvrtka, račun još
  nije poslan kroz ePoslovanje).
- **Više računa odjednom:** označite ih u popisu računa i kliknite **Pošalji**. Šalju se u
  pozadini, za minutu-dvije.
- **Nakon slanja** račun na standardnoj kartici **Fiskalizacija** ima odjeljak
  **ePoslovanje** sa statusom eRačuna. Potpisani eRačun je spremljen u privitke
  (`eRacun_…xml` i `.pdf`). Poslani račun ne može se vratiti u nacrt,
  nego se izdaje knjižno odobrenje.
- **Knjižna odobrenja** šalju se na isti način i pozivaju se na fiskalni broj izvornog računa.
- **Kopija e-poštom kasnije:** poslani račun možete ponovno poslati e-poštom, a fiskalni
  broj i vrijeme izdavanja ostaju isti.

### Kad nešto ne prođe

- **Poruka o grešci pri slanju:** račun ostaje neposlan. Ispravite ono što poruka kaže i
  ponovno kliknite **Pošalji**.
- **Veza se prekinula tijekom slanja:** samo ponovno kliknite **Pošalji**. Odoo prvo pita
  ePoslovanje ima li već taj račun (isti fiskalni broj, kupac i iznos). Ako ima, poveže ga
  umjesto da ga pošalje dvaput. Sinkronizacija to radi i sama.
- **Broj u ePoslovanju već ima drugi račun** (npr. izdan prije prelaska na Odoo): ništa se ne
  šalje. Vratite račun u nacrt, upišite sljedeći slobodni broj, potvrdite ga i ponovno pošaljite.
- **Greška fiskalizacije** (vidi se na računu): kliknite **Ponovi fiskalizaciju**.
- **Porezna nije prihvatila prijavu naplate:** račun dobije poruku, a iznos se prijavi
  ponovno (automatski ili gumbom **Prijavi naplatu**).

### Kad kupac odbije vaš eRačun

Račun dobije poruku s razlogom kupca, a prodavač na računu dobije aktivnost (zadatak).
Provjerite s kupcem i po potrebi izdajte knjižno odobrenje ili ispravljeni račun.

### Naplata (interno knjigovodstvo)

Uplate evidentirajte kao i dosad. Naplata fiskaliziranih računa prijavljuje se Poreznoj
jednom dnevno. Gumb **Prijavi naplatu** na računu prijavi je odmah.

- **Djelomične uplate** prijavljuju se kako dolaze.
- **Uklonjena ili smanjena uplata** (npr. razvezana nakon prijave): razlika se prijavi kao
  ispravak, s negativnim iznosom.
- **Odobrenje nije naplata:** račun storniran odobrenjem ne prijavljuje se kao naplaćen.
  Prijavljuju se samo stvarne uplate (banka, gotovina), pa se gumb **Prijavi naplatu** ne
  prikazuje za iznos zatvoren odobrenjem.
- **Prekid veze pri prijavi:** prijava je možda stigla, pa se ne ponavlja naslijepo. Prije
  sljedeće prijave Odoo provjeri u ePoslovanju je li zaprimljena i naplatu nikad ne prijavi
  dvaput (poruka u chatteru računa).
- Ako račun nije plaćen na transakcijski račun, na kartici **Fiskalizacija** odaberite
  **Način plaćanja**.

### Ulazni eRačuni (interno knjigovodstvo)

**Dobavljači > Ulazni eRačuni**:

- Svaki novi ulazni eRačun pri sinkronizaciji postaje **nacrt računa dobavljača** koji
  provjerite i potvrdite. Dobavljača kojeg nema u Odoo-u Odoo napravi kao pri svakom učitavanju
  eRačuna (poruka u chatteru računa dobavljača). eRačuni primljeni prije prve sinkronizacije ne
  pretvaraju se sami: za njih kliknite **Kreiraj račun dobavljača**.
- Ili kliknite **Odbij eRačun**, odaberite vrstu (N, U ili O) i upišite razlog. Dobavljač
  dobiva obavijest, odbijanje se prijavljuje Poreznoj, a nacrt računa dobavljača se
  otkazuje. Ako Porezna ne prihvati prijavu odbijanja, kliknite **Ponovi prijavu odbijanja**.

### Gdje je sve vidljivo

- **Kupci > Izlazni eRačuni** i **Dobavljači > Ulazni eRačuni**: svi dokumenti u
  ePoslovanju sa statusom, fiskalizacijom i eIzvještavanjem. **Osvježi** ih odmah ažurira
  (inače svakih 30 minuta). Naziv kupca ili dobavljača prikazuje se iz eRačuna, i kad
  kontakta nema u Odoo-u.
- **Arhiva eRačuna:** svaki eRačun (ulazni i izlazni, i bez računa u Odoo-u, npr. kod vanjskog
  knjigovodstva ili računa izdanog u webu ePoslovanja) dobiva potpisani XML i PDF
  vizualizaciju u privicima. Kad otvorite eRačun, PDF se prikazuje sa strane. Arhiva se
  preuzima sama pri sinkronizaciji (do 20 eRačuna po sinkronizaciji, najprije najnoviji);
  ako zatreba odmah, kliknite **Preuzmi arhivu** na eRačunu. Ako račun u Odoo-u već ima
  arhivu, iste datoteke se koriste i ne preuzimaju ponovno.
- Filtri na računima: **ePoslovanje: nije poslano**, **ePoslovanje: greška fiskalizacije**,
  **ePoslovanje: neprijavljena naplata**.
- Filtri na eRačunima: **Bez Odoo dokumenta**, **Greška fiskalizacije**,
  **Greška eIzvještavanja**, **Odbijen**.
- Na računu se gumbi pojavljuju samo kad nešto treba napraviti.

## PDF računa i vlastiti izgled

eRačun nosi PDF vašeg računa, pa kupac vidi vaš izgled. Koristi se isti ispis kao za
e-poštu: onaj postavljen na kupcu, a ako ga nema, onaj na dnevniku prodaje, a inače
standardni račun.

Standardni ispis računa prikazuje fiskalni broj, vrijeme izdavanja, mjesto i operatera.
Vlastiti ispis koji ne nasljeđuje `account.report_invoice_document` dobiva sve fiskalne
podatke jednim retkom:

```xml
<t t-call="l10n_hr_edi_eposlovanje.report_invoice_fiscal_data"/>
```

## Dobro je znati

- **Testno okruženje:** na test.eposlovanje.hr Porezna obično odgovara
  `S006 – Pristupna točka nije ovlaštena`. Fiskalizacija, prijava naplate i odbijanja tada
  pokazuju grešku. To je očekivano i događa se samo na testu. Ako na testu ne želite dnevne
  poruke o neuspjeloj prijavi naplate, isključite zakazanu radnju
  *ePoslovanje: prijavi naplatu* (zakazane radnje u tehničkim postavkama, u načinu rada za
  razvojne programere).
- **Obrtnici** su kontakti tipa **Tvrtka**. Kontakti tipa *Osoba* nikad ne idu kroz
  ePoslovanje, ni kad imaju OIB.
- **Poslovne jedinice primatelja:** na kontaktu hrvatske tvrtke gumb **Jedinice eRačuna**
  prikazuje njezine poslovne jedinice (HR99 kodove) za polje *Šifra poslovne jedinice*.
- Gumb **MER: Prijavi naplatu** iz `l10n_hr_edi` pripada drugom posredniku (moj-eRačun).
  Ovdje je skriven i vidi se samo u načinu rada za razvojne programere.
- **Ispravci standardne lokalizacije:**
  - vrijeme izdavanja po hrvatskom vremenu, u XML-u (HR-BR-2) i na PDF-u;
  - *Matični broj* šalje se kao GLN (0088) samo ako ima 13 znamenki, inače se šalje OIB (9934);
  - UN/ECE kod po jedinici mjere;
  - odobrenje se poziva na fiskalni broj izvornog računa (HR-BR-6).
- **Prava pristupa:** postavke mijenja administrator, a svakodnevni rad obavljaju
  fakturisti i računovođe. Svaka tvrtka vidi samo svoje eRačune.

## Nije uključeno

- Fiskalizacija računa građanima (B2C, Fiskalizacija 1.0, JIR/ZKI).
- Bankovne transakcije iz ePoslovanja.

## Prijevod na hrvatski

- Svi tekstovi modula (izbornici, gumbi, polja, poruke) prevedeni su na hrvatski
  (`i18n/hr.po`), s izrazima iz Zakona o fiskalizaciji (NN 89/25) i uobičajenim
  računovodstvenim izrazima (eRačun, izdavatelj, primatelj, naplata, odbijanje eRačuna,
  eIzvještavanje, odobrenje).
- Modul uz to donosi hrvatski prijevod Odoo-ova modula `l10n_hr_edi` (hrvatska lokalizacija
  eRačuna), koji je u Odoo-u 19 većinom nepreveden (`i18n_extra/hr.po`).
- Prijevodi se učitavaju sami pri instalaciji i nadogradnji modula, za korisnike kojima je
  jezik *Hrvatski*.
- Ako ste hrvatski jezik dodali u bazu **nakon** instalacije modula, učitajte ga ponovno:
  **Postavke**, odjeljak **Jezici**, dodajte (ili ažurirajte) *Hrvatski*. Tako se primijene
  i prijevodi ovog modula.

## Za programere

- ePoslovanje REST API v2 ([dokumentacija](https://doc.eposlovanje.hr)). Glavne krajnje točke:
  - `document/send`, `validate`, `status`, `statuslookup`, `incoming`, `outgoing`, `get`,
    `visualization`, `changestatus`;
  - `ereporting/reportdocument`, `fiscalize`, `paid`, `rejected`, `requests`;
  - `ams/check`, `account/f2settings` (samo čitanje: modul nikad ne mijenja postavke u ePoslovanju).
- Slanje je način slanja standardnog čarobnjaka *Pošalji* (`account.move.send`, način `eposlovanje`).
- Zakazane radnje: *ePoslovanje: sinkronizacija dokumenata* (svakih 30 min) i
  *ePoslovanje: prijavi naplatu* (dnevno, za tvrtke s internim knjigovodstvom).
- Ovisi o `account`, `l10n_hr`, `account_edi_ubl_cii`, `l10n_hr_edi`, `uom`; Python `requests`.
- Kod i tekstovi u kodu su na engleskom, a hrvatski prijevod je u `i18n/hr.po`.
- Automatski testovi (`tests/`, lažni ePoslovanje API – ništa ne ide prema ePoslovanju ni Poreznoj):
  `odoo -d <privremena_baza> -i l10n_hr_edi_eposlovanje --test-enable --test-tags /l10n_hr_edi_eposlovanje --stop-after-init`.

---

Licenca: AGPL-3 · Autor: Kalamiri d.o.o.
