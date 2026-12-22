# Računi za Stripe Checkout

> **In English:** Stripe Checkout Invoices for Odoo 19. A customer pays through Stripe Checkout in any app, and Odoo
> issues the invoice for exactly the amount paid, registers the payment and sends the invoice. Works with any
> localization.
>
> 1. On the standard **Stripe payment provider** in Odoo enter the keys, the state (Test Mode or Enabled) and the
>    payment journal.
> 2. In Stripe add a webhook `https://<your Odoo>/payment/stripe/webhook` (payload style *Snapshot*) with the events
>    `checkout.session.completed` and `checkout.session.async_payment_succeeded`, and copy its signing secret to the
>    provider.
> 3. On each product enter the **Stripe ID** (`price_…` or `prod_…`); its tax must be included in the price.
> 4. In **Settings > Invoicing (Accounting) > Stripe Checkout invoices** choose who issues the invoices and click
>    **Test connection**.
>
> Not included: refunds and credit notes, subscriptions, Stripe Tax, shipping costs, product variants, Stripe fees and
> payouts. Customers from other countries wait for your review. The rest of this document is in Croatian.

Automatski račun za svaku uplatu preko **Stripe Checkouta** u Odoo-u 19, iz bilo koje aplikacije
ili web-stranice, s bilo kojom lokalizacijom (za Hrvatsku vidi odjeljak *Hrvatska*). Kad kupac plati, Stripe javi
Odoo-u (webhook), a Odoo izradi račun, potvrdi ga, evidentira uplatu i pošalje račun kupcu.
Aplikacija u kojoj kupac plaća ne mora znati ništa o Odoo-u.

Stripe se u Odoo-u postavlja na jednom mjestu: na standardnom **pružatelju plaćanja Stripe**
(ključevi, tajni ključ webhooka, testni ili produkcijski način, dnevnik plaćanja). Modul nema
svoje Stripe ključeve ni svoju adresu webhooka.

---

## Što modul radi

| Kupac / Stripe | Odoo |
|---|---|
| Kupac plati u Stripe Checkoutu | Stripe pošalje događaj na standardni webhook Odoo-a; Odoo provjeri potpis i spremi ga (svaki događaj samo jednom) |
| Uplata je uspjela | Odoo pronađe ili izradi kupca, izradi račun s proizvodima povezanima sa Stripeom, **potvrdi** ga, evidentira **uplatu** u dnevnik plaćanja pružatelja Stripe i **pošalje** račun standardnim **Pošalji** |
| Plaćanje s odgodom (npr. SEPA izravno terećenje) | Račun se izdaje tek kad Stripe javi da je novac stigao |
| Kupac je iz druge države | Ništa automatski: događaj čeka pregled (pravila PDV-a, npr. OSS) |
| Novac je u Stripeu već vraćen prije obrade | Ništa automatski: događaj čeka pregled |
| Nešto ne odgovara (nepoznat proizvod, iznos, porez) | Račun se ne izdaje; događaj ima poruku što popraviti i gumb **Obradi ponovno** |

Iznos računa je uvijek **točno** iznos plaćen u Stripeu. Ako se ne slaže, račun se ne
potvrđuje.

Moduli za fiskalizaciju i eRačune rade kao i s bilo kojim drugim računom: račun se samo
potvrdi i pošalje standardnim putem (vidi [Hrvatska](#hrvatska)).

## Prije početka

Postavljanje ima tri koraka: ključevi iz Stripea, pružatelj plaćanja Stripe u Odoo-u i webhook
u Stripeu. Za probu sve napravite u **testnom načinu** Stripea (*Test mode*, u Stripeu se zove i
*Sandbox*), a za stvarne uplate ponovite u **produkcijskom načinu** (*Live mode*): svaki način ima
svoje ključeve i svoj webhook.

### 1. Ključevi u Stripeu

U Stripe Dashboardu (gore desno uključite ili isključite *Test mode*) otvorite
**Developers > API keys**:

- **Publishable key** (`pk_test_…` ili `pk_live_…`): javni ključ, kopirajte ga.
- **Secret key** (`sk_test_…` ili `sk_live_…`): tajni ključ; kliknite *Reveal* i kopirajte ga.
  Stripe produkcijski tajni ključ pokaže samo jednom: spremite ga na sigurno mjesto.

Testni ključevi (`_test_`) rade samo s testnim uplatama, produkcijski (`_live_`) samo sa stvarnima.

### 2. Pružatelj plaćanja Stripe u Odoo-u

**Računovodstvo > Konfiguracija > Pružatelji plaćanja > Stripe** (ili gumb **Pružatelj plaćanja
Stripe** u postavkama modula, vidi [Postavljanje](#postavljanje)). Nazivi polja na tom obrascu su iz
standardnog Odoo-a; ako njihov hrvatski prijevod nije potpun, vide se na engleskom (u zagradi).

- Ne koristite gumb *Connect Stripe* (otvara novi Stripe račun); ključeve upišite ručno.
- **Publishable Key** i **Secret Key**: ključevi iz koraka 1.
- **Webhook Signing Secret**: upisuje se u koraku 3.
- **Stanje** (*State*): **Testni način** (*Test Mode*) za testne ključeve, **Omogućeno**
  (*Enabled*) za produkcijske. Način rada određuje stanje pružatelja: događaj iz Stripea koji nije
  iz istog načina ne obrađuje se (greška s porukom), da testna uplata nikad ne postane pravi račun.
- **Dnevnik plaćanja** (*Payment Journal*, kartica *Configuration*): bankovni dnevnik za stanje na
  Stripeu (npr. *Stripe*, napravite ga u *Računovodstvo > Konfiguracija > Dnevnici*). U njega se
  evidentiraju uplate, s načinom plaćanja Stripe.
- **Objava:** kad pružatelja postavite na *Omogućeno*, Odoo ga sam objavi, pa ga kupci vide kao
  način plaćanja na portalu (plaćanje računa) i web-stranici. Ako kupci ne trebaju plaćati
  karticom i u Odoo-u, poništite objavu (gumb *Unpublish* u zaglavlju obrasca). Za ovaj modul
  objava nije potrebna.

### 3. Webhook u Stripeu

Stripe šalje događaje na standardnu adresu webhooka Odoo-a: **`https://<adresa Odoo-a>/payment/stripe/webhook`**
(ista adresa za Odoo-ova plaćanja i za Stripe Checkout).

U Stripe Dashboardu, u istom načinu rada kao ključevi: **Developers > Webhooks > Add endpoint**
(novije sučelje: *Add destination*, *Events from: Your account*, **Payload style: Snapshot**, zatim
*Webhook endpoint*; s *Thin* događaji nemaju podatke o uplati i Odoo ih ne vidi):

1. **Endpoint URL:** `https://<adresa Odoo-a>/payment/stripe/webhook`.
2. **Events** (*Select events*): `checkout.session.completed` i
   `checkout.session.async_payment_succeeded`. Ako kupci plaćaju i u Odoo-u (objavljen pružatelj),
   dodajte i događaje koje Odoo koristi za svoja plaćanja: `payment_intent.processing`,
   `payment_intent.amount_capturable_updated`, `payment_intent.succeeded`,
   `payment_intent.payment_failed`, `payment_intent.canceled`, `setup_intent.succeeded`,
   `charge.refunded`, `charge.refund.updated`.
3. Spremite (*Add endpoint*), na stranici webhooka kliknite **Signing secret > Reveal** i kopirajte
   ga (`whsec_…`) u polje **Webhook Signing Secret** pružatelja plaćanja Stripe u Odoo-u.

Gumb **Generate your webhook** na pružatelju plaćanja sam napravi webhook u Stripeu i upiše
*Signing secret*, ali samo s Odoo-ovim događajima za plaćanja: u Stripeu tom webhooku zatim dodajte
(*Edit*, *Select events*) i `checkout.session.completed` i `checkout.session.async_payment_succeeded`.
Pružatelj ima jedan *Signing secret*, pa svi događaji moraju ići na **isti** webhook.

**Potvrde e-poštom** iz Stripea (*Settings > Customer emails > Successful payments*) isključite:
kupac dobiva račun iz Odoo-a.

### Aplikacija koja otvara Checkout

- Stavke moraju koristiti **cijene iz Stripea** (Price ID `price_…`). Cijene upisane u
  trenutku plaćanja (`price_data`) Stripe svaki put sprema kao novi proizvod, pa ih modul
  ne može povezati s proizvodom u Odoo-u.
- Za račune **tvrtkama** uključite prikupljanje poreznog broja (`tax_id_collection`) i
  adrese (`billing_address_collection`). Bez toga su svi kupci pojedinci.
- Ako aplikacija sama izdaje račune ili ih šalje u Odoo, za iste uplate **ne** šaljite ove
  događaje u Odoo: račun bi bio izdan dvaput.

### Ostalo u Odoo-u

- **Odoo 19** s Računovodstvom ili Fakturiranjem; Stripe pružatelj plaćanja (`payment_stripe`)
  instalira se sam s ovim modulom. Modul ne ovisi ni o jednoj lokalizaciji ni modulu za
  fiskalizaciju: račun se potvrđuje i šalje standardno, pa radi s onim što je instalirano.
- **Porezi uključeni u cijenu:** cijene u Stripeu su s porezom, pa porez na proizvodima mora
  biti uključen u cijenu. U *Računovodstvo > Konfiguracija > Porezi* otvorite porez (ili
  napravite novi, npr. „PDV 25 % uključen“) i u polju **Uključeno u cijenu** odaberite
  **Porez uključen**. Porez koji nije uključen u cijenu zaustavi obradu s porukom.
- **Proizvodi:** na svakom proizvodu koji se prodaje preko Stripea, kartica **Opći podaci**,
  polje **Stripe ID**: Price ID (`price_…`) ili Product ID (`prod_…`) iz Stripea. Product ID
  vrijedi za sve cijene tog proizvoda; to je praktično jer se cijena u Stripeu ne može
  mijenjati, nego se radi nova (s novim Price ID-em). Modul prvo traži po Price ID-u, zatim
  po Product ID-u. Proizvodi s varijantama nisu podržani.

## Postavljanje

Postavke vidi i mijenja samo administrator. Svaka tvrtka ima svoje.

U **Postavke > Računovodstvo**, odjeljak **Plaćanja kupaca**, dio **Računi za Stripe Checkout**:

- **Pružatelj plaćanja Stripe:** otvara pružatelja plaćanja Stripe ove tvrtke (ključevi,
  webhook, način rada, dnevnik plaćanja; vidi [Prije početka](#prije-početka)). Tvrtki koja ga
  nema (npr. tvrtka dodana nakon instalacije Stripea) napravi ga, isključenog i bez ključeva.
- **Dnevnik prodaje za Stripe:** neobavezno; prazno znači zadani dnevnik prodaje tvrtke, kao za
  svaki drugi račun. Odaberite drugi dnevnik samo ako računi iz Stripea trebaju poseban niz.
- **Račune izdaje:** korisnik u čije se ime računi izrađuju, potvrđuju i šalju (prodavač,
  pošiljatelj e-pošte; kod fiskalizacije operater). Obavezno.

Uplate preko Stripe Checkouta fakturiraju se čim je pružatelj plaćanja Stripe **Omogućeno** ili u
**Testnom načinu** i ima tajni ključ (*Secret Key*) i tajni ključ webhooka (*Webhook Signing
Secret*). Kad je pružatelj isključen (*Onemogućeno*), Odoo odbija događaje iz Stripea, a Stripe ih
ponavlja do 3 dana.

Kliknite **Provjeri vezu**. Modul tajnim ključem pružatelja čita iz Stripea (Checkout Sessions,
PaymentIntents, Charges) i javi što još nedostaje. Provjeri i:

- ima li u Stripeu webhook (*Snapshot*) s adresom `…/payment/stripe/webhook` i događajima
  `checkout.session.completed` i `checkout.session.async_payment_succeeded`;
- je li tajni ključ iz istog načina rada (testni / produkcijski) kao stanje pružatelja i zadnji
  primljeni događaj;
- stiže li događaj u ovu bazu: na adresu webhooka pošalje probni događaj potpisan tajnim ključem
  webhooka, kao što to radi Stripe.

**Više tvrtki:** adresa webhooka je svima ista. Svaka tvrtka ima svog pružatelja plaćanja Stripe
(svoje ključeve i svoj webhook u Stripeu); tvrtka se određuje po tome čiji tajni ključ webhooka
potvrdi potpis događaja.

## Nadogradnja s verzije 19.0.1.3.0

Do verzije 19.0.1.3.0 modul je imao svoje Stripe postavke i adresu webhooka `/stripe/webhook`.
Pri nadogradnji se za svaku tvrtku na njezina pružatelja plaćanja Stripe prenese ono što on još
nema: API ključ (u *Secret Key*), tajni ključ webhooka i dnevnik plaćanja (zapis u logu
poslužitelja). Pružatelj se ne uključuje sam. Nakon nadogradnje:

1. Na pružatelju plaćanja Stripe upišite **Publishable Key**; ako je preneseni ključ bio
   ograničeni (`rk_…`), a kupci će plaćati i u Odoo-u, zamijenite ga tajnim ključem (`sk_…`).
   Postavite stanje (*Testni način* ili *Omogućeno*) i provjerite objavu.
2. U Stripeu na postojećem webhooku promijenite **Endpoint URL** u
   `https://<adresa Odoo-a>/payment/stripe/webhook` (*Signing secret* ostaje isti). Ako ispred
   Odoo-a proxy propušta samo neke adrese, dopustite `/payment/stripe/webhook`.
3. **Provjeri vezu** u postavkama.

Stara adresa `/stripe/webhook` više ne postoji; događaje koje Stripe u međuvremenu nije uspio
predati ponavlja do 3 dana, pa se ništa ne gubi ako se to napravi odmah.

## Baza podataka

Stripe šalje događaje bez prijave, pa Odoo mora sam znati u koju bazu ih spremiti:

1. **Jedna baza na poslužitelju:** ne treba ništa.
2. **Više baza, svaka na svojoj adresi:** filtar baza (`dbfilter`) u konfiguraciji Odoo-a,
   npr. `dbfilter = ^%d$` (baza po prvom dijelu adrese: `racuni.example.com` → baza
   `racuni`). Stripe koristi adresu te baze.
3. **Više baza, zaglavlje od proxyja:** proxy ispred Odoo-a (npr. nginx, Cloudflare) za
   adresu webhooka postavi zaglavlje `X-Odoo-Database: <naziv baze>`. Odoo 19 ga sam
   koristi; ako je postavljen `dbfilter`, mora dopustiti tu bazu. Primjer: posebna
   poddomena za webhook testne baze, na kojoj proxy dodaje `X-Odoo-Database: test`; u Stripeu
   (testni način) je tada adresa webhooka `https://<ta poddomena>/payment/stripe/webhook`.

Bez toga Odoo na adresu webhooka odgovara *404 Not Found*, a Stripe ponavlja slanje do
3 dana (pa se ništa ne gubi dok se ne popravi). **Provjeri vezu** šalje probni događaj na adresu
Odoo-a iz parametra `web.base.url`; ako Stripe koristi drugu adresu (poddomenu), nju provjerite
u Stripeu (*Developers > Webhooks*, isporuke događaja).

## Svakodnevni rad

Ne treba raditi ništa: računi se izdaju sami nekoliko sekundi nakon plaćanja. Pregled je u
**Računovodstvo > Kupci > Stripe događaji** (filtri **Greške** i **Potreban pregled**).

| Status | Značenje | Što napraviti |
|---|---|---|
| **Primljen** | Čeka obradu (ako Stripe nije dostupan ili netko upravo mijenja iste podatke, ponavlja se svake minute) | Ništa |
| **Obrađen** | Račun izdan, plaćen i poslan | Ništa |
| **Greška** | Poruka kaže što ne valja | Popravite uzrok i kliknite **Obradi ponovno**, ili izdajte račun ručno i kliknite **Preskoči** |
| **Potreban pregled** | Kupac iz druge države ili već vraćena uplata (poruka kaže što) | Provjerite pravila PDV-a, odnosno treba li račun; **Obradi** izdaje račun na cijelu uplatu s porezima s proizvoda, **Preskoči** ako ga ne treba ili ga izdate ručno |
| **Preskočen** | Nema računa: nije plaćeno (još), ništa se nije platilo (popust 100 %), nije jednokratna uplata, uplata je već fakturirana ili ste preskočili | Ništa |

Česte greške:

- **Nema proizvoda sa Stripe ID-em:** upišite Price ID ili Product ID iz poruke u polje
  **Stripe ID** na proizvodu, pa **Obradi ponovno**.
- **Porez nije uključen u cijenu:** vidi [Prije početka](#prije-početka).
- **Iznos računa nije iznos plaćen u Stripeu:** troškovi dostave i porez koji računa Stripe
  (*Stripe Tax*) nisu podržani.
- **Račun je izrađen i plaćen, ali nije poslan:** npr. poslužitelj e-pošte nije radio ili kupac
  nema adresu e-pošte (upišite je na kupcu).
  **Obradi ponovno** ga samo pošalje (drugi račun se ne izdaje).

**Kupac:** pojedinac se traži po e-mailu (ne među kontaktima tvrtki), a tvrtka po poreznom broju, pa
po e-mailu među tvrtkama bez poreznog broja (tvrtka s drugim poreznim brojem je druga tvrtka). Novi
kupac dobije ime, e-mail, adresu i državu iz Stripea i jezik stranice za plaćanje (ako je taj jezik
instaliran). Postojećem kupcu se podaci ne mijenjaju, samo se tvrtki upiše porezni broj ili e-mail
ako ga nema.

**Račun:** datum računa je dan izdavanja (dan obrade), **datum dostave** i datum uplate su dan
plaćanja. Uvjeti plaćanja kupca (npr. 30 dana) se ne koriste, jer je račun već plaćen. Uplata je u
valuti računa. ID uplate u Stripeu (`pi_…`), po kojem se uplata nađe u Stripeu, je u opisu
uplate, na događaju i u chatteru računa, zajedno s ID-em Checkout sesije (`cs_…`); na ispisu
računa se ne pojavljuje. Popust (promo kod) je na stavci kao postotak; ako postotak ne daje točan
iznos, popust je uključen u jediničnu cijenu.

## Hrvatska

- **Pojedinci** (kupac nije tvrtka) idu u **Fiskalizaciju 1.0** modulom koji je instaliran: račun
  se fiskalizira pri potvrdi. Ako je to modul `l10n_hr_cis` (nije obavezan), ovaj modul prije
  potvrde postavi i način plaćanja prema onome kako je kupac stvarno platio:
  *Kartica* (i Apple Pay, Google Pay, Link), *Transakcijski račun* (SEPA izravno terećenje,
  bankovni prijenos) ili *Ostalo* (npr. PayPal).
- **Tvrtke s hrvatskim OIB-om** idu u **Fiskalizaciju 2.0** (eRačun) preko modula koji to radi
  pri slanju (npr. `l10n_hr_edi_eposlovanje`).
- Proizvodi povezani sa Stripeom moraju imati **KPD šifru** (polje *KPD šifra*, engl. *KPD category*,
  na proizvodu): hrvatska lokalizacija (`l10n_hr_edi`) bez nje ne šalje račun. Inače se račun
  izradi i plati, ali ne pošalje (greška na događaju).
- Korisnik iz postavke **Račune izdaje** mora imati **osobni OIB** (polje *Osobni OIB*, engl.
  *Personal OIB*, na kontaktu): to je operater na fiskaliziranom računu.
- Račun je uvijek s datumom obrade (Fiskalizacija 1.0 traži današnji datum), a dan plaćanja je u
  **Datum dostave**.

## Testiranje

U Stripeu uključite **Test mode**; testna baza ima pružatelja plaćanja Stripe u **Testnom
načinu** s testnim ključevima i svoj testni webhook. Plaćanje testnom karticom
(`4242 4242 4242 4242`) izdaje račun u testnoj bazi. Lokalno, sa
[Stripe CLI](https://docs.stripe.com/stripe-cli):

```sh
stripe listen --forward-to localhost:8069/payment/stripe/webhook   # ispiše whsec_… za Webhook Signing Secret
stripe trigger checkout.session.completed
```

Događaj iz `stripe trigger` ima proizvod koji Stripe napravi za probu: obrada javi grešku
„nema proizvoda“, što pokazuje da veza radi. Za cijeli tijek platite stvarnom Checkout
sesijom s cijenom iz Stripea.

## Nije uključeno

- Povrati novca (`charge.refunded`) i knjižna odobrenja: odobrenje izdajte ručno.
- Naknade Stripea i isplate na banku (izvadak): npr. OCA `account_statement_import_online_stripe`.
- Pretplate (`mode = subscription`), troškovi dostave, *Stripe Tax*, proizvodi s varijantama.
- Automatska obrada kupaca iz drugih država.

## Prijevod na hrvatski

Svi tekstovi modula (izbornici, polja, gumbi, poruke) prevedeni su na hrvatski (`i18n/hr.po`),
uz izraze iz Zakona o fiskalizaciji (NN 89/25) i hrvatske računovodstvene prakse. Nazivi iz
Stripea (npr. *Checkout Session*, *Price ID*, *Signing secret*) ostaju kao u Stripeu, da ih lakše
nađete u njegovom sučelju.

Prijevodi se učitavaju sami pri instalaciji i nadogradnji modula. Ako ste hrvatski jezik dodali
u bazu nakon instalacije modula, učitajte ga ponovno: *Postavke → Jezici*, dodajte ili ažurirajte
**Hrvatski**.

---

## Za programere

- **Ovisnosti:** `account`, `account_payment` (dnevnik plaćanja pružatelja), `payment_stripe`
  (pružatelj plaćanja Stripe) i `requests`. Bez ovisnosti o lokalizaciji i fiskalizaciji:
  `l10n_hr_cis_payment_method` se postavlja samo ako polje postoji (modul `l10n_hr_cis`).
  Stripe Python biblioteka se ne koristi.
- **Pružatelj:** tvrtka → `payment.provider` s `code = 'stripe'` i njezinim `company_id`
  (`_stripe_checkout_get_provider`, prvo neisključeni). Uključeno za fakturiranje: stanje
  `enabled` ili `test`, `stripe_secret_key` i `stripe_webhook_secret` (preko
  `payment_stripe.utils`). Način rada događaja (`livemode`) mora biti `state == 'enabled'`.
- **Webhook:** nasljeđuje `StripeController.stripe_webhook` (`POST /payment/stripe/webhook`,
  `@http.route()` bez argumenata preuzima rutu). Događaji `checkout.session.completed` i
  `checkout.session.async_payment_succeeded`: potpis `Stripe-Signature` = HMAC-SHA256 nad
  `"{t}.{tijelo}"`, tolerancija 300 s, svi `v1` potpisi (rotacija tajnog ključa); provjerava se
  tajnim ključem webhooka svakog uključenog pružatelja, tvrtka = tvrtka pružatelja čiji ključ
  potvrdi potpis. Nijedan → 400. `stripe.event.name` (event ID) je jedinstven; odgovor 200 odmah,
  obradu pokrene cron (`_trigger`), koji radi i svake minute. Probni događaj `odoo.url_check`
  (Provjeri vezu) samo se provjeri. Svi ostali događaji idu standardnom `super()`.
- **Stripe API:** `payment.provider._send_api_request('GET', …)` iz `payment_stripe`
  (autentikacija, zapisnik i greške su standardni). Za te zahtjeve kontekst
  `stripe_checkout_api_version` i nadjačani `_get_stripe_extra_request_headers` traže verziju API-ja
  `2024-06-20` (zaglavlje `Stripe-Version`), neovisno o verziji `payment_stripe` i zadanoj verziji
  računa; ostali zahtjevi pružatelja su nepromijenjeni. `ValidationError` iz `_send_api_request`
  pretvara se po uzroku (`requests` greška u `__context__`): bez odgovora, 429 i 5xx → događaj ostaje
  *Primljen* i ponavlja se; 401, 403 i ostalo → greška s porukom što popraviti.
- **Obrada** (`stripe.event._stripe_process`): zaključavanje svih događaja iste Checkout sesije
  (`try_lock_for_update`, ponovno nakon commita), pa ih dva radnika nikad ne fakturiraju istovremeno,
  rad kao korisnik iz postavke (`with_user(…).sudo()`, njegova vremenska zona i jezik).
  Korak A u savepointu: `checkout/sessions/{id}` (`expand[]=payment_intent.latest_charge`)
  i `…/line_items`, kupac, račun, provjera poreza i iznosa, `action_post`, uplata
  (`account.payment.register` u `provider.journal_id`, način plaćanja = ulazna linija tog dnevnika s
  `payment_provider_id` = pružatelj, inače prva ulazna); zatim **commit**, da moduli koji rade u
  `cr.postcommit` (npr. fiskalizacija) završe prije slanja. Korak B:
  `account.move.send._generate_and_send_invoices` (zadani način slanja kupca); budući da slanje smije
  samo commitati, u produkciji je bez savepointa (greška → rollback). `psycopg2.OperationalError`
  (istovremena izmjena istih podataka) → događaj ostaje *Primljen* i ponavlja se.
- **Proširenje:** `_stripe_prepare_invoice_vals(session, lines, products, partner, currency)`
  vraća vrijednosti računa prije potvrde; modul za fiskalizaciju ga nasljeđuje i dodaje svoja
  polja prema `_stripe_payment_method_type(session)`, stvarno korištenoj metodi plaćanja iz
  Chargea (`card`, `sepa_debit`, …). Za `l10n_hr_cis` to radi ovaj modul sam.
- **Prava:** postavke (dnevnik prodaje, korisnik) imaju `groups="base.group_system"`, ključevi su na
  pružatelju (`base.group_system` u `payment_stripe`); događaje vide i obrađuju
  `account.group_account_invoice`, čitaju `account.group_account_readonly`; pravilo zapisa po tvrtki.
- **Nadogradnja 19.0.1.4.0:** `migrations/19.0.1.4.0/post-migrate.py` čita stare stupce
  `res_company.stripe_checkout_*` (SQL) i pružatelju tvrtke upiše što nema (ORM, zbog dnevnika);
  ne stvara pružatelja i ne mijenja mu stanje. Stare stupce Odoo briše na kraju nadogradnje.
- **Testovi:** `tests/` (pružatelj Stripe testne tvrtke u testnom načinu, lažni Stripe API kroz
  `patch` na `payment.provider._send_api_request`), pokretanje
  `--test-tags /account_stripe_checkout_invoice`.
