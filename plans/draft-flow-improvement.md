# Plan poprawy jakości diagramów generowanych w Draft flow

> **Status:** audyt i plan — **nie wdrożono jeszcze żadnych zmian w kodzie generowania diagramów.**
> **Zakres audytu:** bieżące repozytorium, gałąź `feat/double-click-planned-flow-opens-latest-run`.
> **Uwaga terminologiczna (ważna dla całego planu):** w tym repozytorium „diagram" w kontekście
> Draft flow **nie jest** diagramem Mermaid/ERD/sequence ani żadnym innym typem diagramu tekstowego
> generowanym przez model. Diagramem jest **wizualny graf flow** (położenia węzłów i krawędzie)
> wyznaczony z JSON-a draftu i narysowany przez `backend/app/static/js/views/flow-diagram.js`.
> Nie istnieje w kodzie wybór „typu diagramu" (np. flowchart vs. sekwencyjny) — wybór, który dziś
> realnie występuje, to: (a) **rodzaj węzła** (`kind`) i (b) **strategia układu** węzłów na płaszczyźnie.
> Plan poniżej opisuje oba poziomy i proponuje ich świadome zarządzanie.

---

## 1) Stan obecny

### 1.1 Potok end-to-end

1. **Włącznik w composerze czatu.** Przełącznik „Draft flow" + zakres docelowy (`global` /
   `project`, opcjonalnie wybrany projekt) są przechowywane per sesja w `localStorage`
   (`backend/app/static/js/views/chat.js:546-560`).
2. **Wstrzyknięcie kontraktu przy kolejkowaniu tury.** Gdy `body.flow_builder` jest ustawione,
   `create_turn` dopisuje po `prepare_prompt` sekcję zbudowaną przez
   `flow_draft.section_for_session()` (`backend/app/api/routes/sessions.py:427` i ścieżka
   regeneracji `:561`). Sekcja celowo omija render szablonu flow (katalog zawiera nawiasy klamrowe
   szablonów `{{ … }}`).
3. **Katalog + kontrakt promptu.** `flow_draft.catalog()` (`backend/app/services/flow_draft.py:46`)
   zbiera agentów, komendy, istniejące flow, mapy, runnerów, zbiory env i presety uprawnień —
   **ściśle według zakresu docelowego** (globalny draft widzi tylko bibliotekę globalną, nawet
   z sesji projektowej). `catalog_section()` (`flow_draft.py:152`) składa prompt: zasady, kształt
   odpowiedzi (jedna linia „Plan: …", dokładnie jeden blok ` ```flow-draft ` z JSON-em, maks.
   2–3 zdania założeń), reguły JSON (tylko id z katalogu lub własne `definitions`, rodzaje węzłów,
   szablony `{{ inputs.* }}` / `{{ nodes.<key>.output.* }}`, warunki krawędzi, decyzje, cykle
   wyłącznie warunkowe z `max_iterations`, „self-check" przed wysłaniem) oraz wypis katalogu.
4. **Odpowiedź agenta.** Model ma zwrócić prozę + jeden blok JSON. Kontrakt jest egzekwowany
   wyłącznie prośbą w prompcie; brak walidacji po stronie serwera na tym etapie.
5. **Parsowanie po stronie klienta.** `extractDraftBlocks()` (`chat.js:1746`) wyciąga bloki
   `flow-draft`/`flow`/`draft` (w turze draftowej także `json`/bez tagu, a w ostateczności
   pierwszy `{ … }` w odpowiedzi). Warunek przyjęcia: JSON parsuje się i `nodes` jest niepustą
   tablicą. Podczas streamowania `draftStreamingSplit()` (`chat.js:1870`) pokazuje „pigułki"
   etykiet wyciągniętych regexem z częściowego JSON-a.
6. **Karta draftu (prezentacja przed zapisem).** `draftCardHtml()` (`chat.js:1962`) renderuje
   draft jako **listę kroków** w kolejności z `draftLevels()` (`chat.js:1799` — poziomy
   topologiczne, stabilne sortowanie tylko po poziomie), z odnośnikami do nazw z katalogu,
   rozwijanymi promptami/komendami/cases, sekcją `definitions`, jednym lintem (dosłowna nazwa
   wartości mapy bez `map_keys`) i diff-em względem poprzedniego draftu. **Karta nie pokazuje
   diagramu** — użytkownik widzi listę, a nie układ grafu.
7. **„Tidy" (transformacje klienta).** Przyciski `draftTransform()` (`chat.js:1913`):
   *Parallelize independent steps*, *Approval before scripts*, *Literals → map keys*,
   *Detach maps*. Operują na kopii draftu w pamięci klienta (`draftOverrides`).
8. **Zapis.** Obsługa `draft-save` (`chat.js:3164`) odrzuca `x`/`y`/`position` modelu, filtruje
   krawędzie do znanych kluczy, liczy pozycje przez `layoutFlowGraph(nodes, edges, { direction: 'lr' })`
   (`chat.js:3181`) i wysyła do `POST /api/flow-draft/apply` (gdy są `definitions`) lub
   `POST /api/flows` (w przeciwnym razie).
9. **Serwer.** `POST /flow-draft/apply` (`backend/app/api/routes/flows.py:329`) tworzy/reużywa
   definicje, przepisuje `agent_key`/`command_key` na prawdziwe id, a dopiero potem waliduje graf
   (istnienie agentów/komend/flow, niepuste prompty, `conditional_cycle_problems`,
   `decision_problems`, `max_iterations_problems` z `backend/app/flows/order.py:229,247,260`)
   i wstawia flow przez wspólne `_insert_flow` → `_graph()` (`flows.py:140`).
   `POST /flows` **nie wykonuje** tej walidacji docelowej — tylko „czyszczenie" w `_graph()`
   (ciche odrzucenie węzłów bez klucza i krawędzi do nieistniejących/self-loop, domyślny
   `kind: agent`, domyślny warunek `always`).
10. **Edytor i podglądy.** Po zapisaniu flow otwiera się w edytorze (`flow-canvas.js`), który
    szanuje zapisane pozycje. Edytor oferuje 4 układy (`LAYOUT_MODES`, `flow-canvas.js:5141`):
    `autolayout` (relaksacja siłowa), `flow-right`, `flow-down`, `wrapped` (serpentyna dopasowana
    do proporcji panełu). Podglądy tylko do odczytu (`mountFlowDiagram`, `flow-diagram.js:840`)
    używają zapisanych pozycji, a gdy ich brak — prostego `layeredLayout()` (`flow-diagram.js:703`).
    `layoutFlowGraph()` (`flow-diagram.js:139`) to warstwowy układ Sugiyamy: warstwy wg najdłuższej
    ścieżki, dummy-lane dla długich krawędzi, sweepy barycentre/median ograniczające skrzyżowania,
    opcjonalne pasy serpentyny (`bands: 'auto'` dobiera liczbę pasów wg `paneAspect`).
    `autolayoutGraph()` (`flow-diagram.js:378`) to osobny układ organiczny (siatki serpentyny +
    relaksacja + scoring skrzyżowań/długości).

### 1.2 Jak dziś wybierany jest „typ diagramu"

- **Brak wyboru typu diagramu.** Jedyna swoboda modelu to dobór `kind` węzłów. Prompt główny
  wymienia: `agent`, `script`, `approval`, `subflow`, `decision` (`flow_draft.py:203-206`) —
  **nie wymienia `foreach` ani `note`**, mimo że karta (`DRAFT_KIND_META`, `chat.js:1857`) i
  edytor je obsługują, a copilot `add_step` je zna.
- **Układ jest ustalony, nie wybierany:** zapis zawsze używa `layoutFlowGraph(..., { direction: 'lr' })`
  bez `bands` (domyślnie `0` = jeden pas od pierwszego do ostatniego kroku) i bez `paneAspect`.
  `autolayoutGraph` **nigdy nie jest wywoływany z ścieżki draftu** — tylko ręcznie z edytora.
  Model może zaproponować `position` w JSON-ie, ale zapis je **odrzuca** (`chat.js:3172`).
- **Prezentacja przed zapisem to lista, nie diagram.** Pozycje wylicza się dopiero w momencie
  zapisu; użytkownik nie widzi, czy graf się plącze, zanim kliknie „Save".

### 1.3 Jak budowana jest treść diagramu

- Treść (nazwy, etykiety, prompty, warunki, `cases`, `output_schema`, `definitions`) generuje
  **model agenta** na podstawie: treści rozmowy, zasad z `catalog_section()` i (opcjonalnie)
  wstawionego ręcznie przez użytkownika szablonu z biblioteki 10 promptów startowych
  (`backend/app/chat_prompts_seed.json`, ładowanej przez `backend/app/services/chat_prompts.py`).
  Szablony te są dobrowolne i wstawiane do pola wiadomości — nie są częścią kontraktu systemowego.
- Jedyny przykład kształtu w prompcie to łańcuch 2 kroków (`flow_draft.py:185-196`); rozgałęzienie
  pokazano tylko w jednym przykładzie `decision` (`flow_draft.py:212-217`). Brak przykładów:
  równoległych gałęzi, pętli naprawczej, `foreach`, `note`, grupowania.
- Druga, słabsza ścieżka: copilot `draft_flow` (`backend/app/services/copilot.py:68`) — osobny
  prompt: tylko `agent`/`script`/`approval`, odnośniki **po nazwach** (`agent_key` = nazwa
  katalogowa), maks. 2–6 węzłów, bez `decision`/`subflow`/`output_schema`/`max_iterations`;
  zapis przez `saveCopilotDraft()` (`chat.js:1676`) używa tego samego `layoutFlowGraph(..., 'lr')`.

### 1.4 Walidacja i prezentacja wyników

| Etap | Co sprawdza | Czego nie sprawdza / skutki uboczne |
|---|---|---|
| Prompt (model) | „Self-check" przed wysłaniem (`flow_draft.py:223-227`) | Egzekwowane tylko prośbą; brak zwrotnego sygnału |
| Parsowanie klienta | JSON parsuje się, `nodes` niepuste | Błędy JSON = brak karty, surowy tekst; brak komunikatu diagnostycznego |
| Karta | 1 lint: dosłowna wartość mapy bez `map_keys`; diff vs. poprzedni draft | Brak: osiągalności, sierot, duplikatów etykiet, długości etykiet, `output_schema` przy konsumowanych wynikach, poprawności warunków, cykli |
| Zapis (klient) | Filtr krawędzi do znanych kluczy | **Ciche** odrzucanie krawędzi; brak raportu |
| `POST /flow-draft/apply` | Pełna walidacja docelowa grafu (`flows.py:611-653`) | Tylko gdy są `definitions`; błąd = cały zapis odrzucony, użytkownik musi prosić model o poprawkę w nowej turze |
| `POST /flows` | Tylko normalizacja `_graph()` | **Brak walidacji** — flow z błędnymi odnośnikami/promptami zapisuje się „po cichu" |
| Po zapisie | `POST /flows/{id}/validate` (`flows.py:752`) | Nie jest wywoływany przez ścieżkę draftu |

### 1.5 Czynniki wpływające dziś na jakość, czytelność i dopasowanie

- **Jakość treści:** kompletność i zwięzłość opisów w katalogu (skracane do 200 zn., katalog
  obcięty do 80 pozycji na rodzaj — `flow_draft.py:30,56-95`); siła modelu i zgodność z kontraktem;
  czy użytkownik wstawił szablon z biblioteki.
- **Czytelność:** wyłącznie `layoutFlowGraph` w jednym paśmie `lr`; rozmiar węzła szacowany tylko
  z liczby linii etykiety (`flow-diagram.js:152-156`); brak uwzględnienia długości podtytułów,
  etykiet warunków, pętli powrotnych. Długie łańcuchy stają się bardzo szerokie i są zmniejszane
  przez `fit()` podglądu.
- **Dopasowanie:** zakres (`global` vs. `project`) i reguły map (`definitions.maps`) są dobrze
  opisane; słabo opisane są równoległość (kiedy nie łączyć kroków krawędzią), decyzje (kiedy
  `decision`, a kiedy warunek na krawędzi), pętle i `foreach`.

---

## 2) Problemy i luki jakościowe

1. **Brak podglądu diagramu przed zapisem.** Użytkownik akceptuje listę kroków; dopiero po zapisie
   widzi graf. Zły układ (plątanina, pętla przez środek) odkrywa się po fakcie, a poprawka wymaga
   edycji ręcznej lub nowej tury. *(Powiązane: `chat.js:1962`, `chat.js:3181`.)*
2. **Układ jest sztywny i nieadekwatny do kształtu grafu.** Zawsze `lr` + jeden pas. Długie
   łańcuchy, szerokie rozgałęzienia i pętle powrotne nie mają strategii; gotowe mechanizmy
   (`bands: 'auto'`, `autolayoutGraph`) istnieją, ale ścieżka draftu ich nie używa.
   *(Powiązane: `chat.js:3181`, `chat.js:1676`, `flow-canvas.js:5141`.)*
3. **Brak pętli iteracyjnej poprawy.** Jedyny „self-check" leży w prompcie modelu. Gdy zapis się
   nie powiedzie, użytkownik dostaje komunikat błędu i musi sam prosić o poprawkę; system nie
   zwraca ustrukturyzowanej listy problemów modelowi ani nie porównuje jakości kolejnych prób.
4. **Asymetria walidacji przy zapisie.** Draft z `definitions` jest walidowany docelowo, draft bez
   nich (`POST /flows`) przechodzi bez kontroli referencji i pustych promptów. Ten sam draft może
   więc „przejść" albo „wpaść" w zależności od tego, czy zawiera definicje. *(Powiązane:
   `flows.py:329` vs. `flows.py:231`.)*
5. **Cicha utrata danych.** Klient filtruje krawędzie do znanych kluczy (`chat.js:3178`),
   `_graph()` odrzuca węzły bez klucza i błędne krawędzie (`flows.py:140-186`) — bez raportu.
   Draft, który model uznał za kompletny, może zostać zapisany uboższy, a użytkownik tego nie wie.
6. **Niespójny zestaw rodzajów węzłów między ścieżkami.** Prompt główny nie zna `foreach`/`note`;
   copilot `draft_flow` nie zna `decision`/`subflow`/`foreach`/`note` i używa nazw zamiast id.
   Model często „schodzi" do łańcucha agentów zamiast użyć decyzji/pętli. *(Powiązane:
   `flow_draft.py:203`, `copilot.py:68`.)*
7. **Słabe zasady treści diagramu.** Brak reguł dla etykiet (długość, forma czasownika), kluczy,
   nazewnictwa, deklaracji wejść, obowiązkowych `output_schema` przy konsumowaniu wyników,
   wyczerpujących `cases` z `default`, kryterium „kiedy approval, a kiedy decision". Przykład
   kształtu pokazuje tylko prosty łańcuch.
8. **Transformacje „Tidy" są heurystykami bez walidacji.** `parallel` usuwa krawędzie na podstawie
   dopasowania tekstowego `nodes.<key>.` w prompcie (`chat.js:1917-1927`); `gate` przepisuje
   wszystkie krawędzie wchodzące do skryptu (`chat.js:1928-1944`) — bez sprawdzenia, czy wynik
   nadal przechodzi walidację ani czy użytkownik widzi różnicę w układzie.
9. **`draftLevels` maskuje problemy grafu.** Sortowanie tylko po poziomie topologicznym
   (`chat.js:1799`) przy cyklach „rozjeżdża" poziomy po `keys.length` przebiegach, ale karta i tak
   pokazuje porządek bez ostrzeżenia o cyklu. Kolejność w karcie może więc sugerować DAG tam,
   gdzie jest pętla.
10. **Brak metryk i testów jakości układu.** Żaden test nie obejmuje `layoutFlowGraph`,
    `autolayoutGraph`, `draftLevels`, `extractDraftBlocks` ani `draftTransform`
    (potwierdzone przeszukiwaniem `backend/tests/` i `tests/`). `test_diagram_js.py` testuje
    jedynie `planLayout`/`frameBox` i helpery podwójnego kliku. Jakość układu nie jest mierzona.
11. **Ciche obcięcie katalogu.** Limit 80 pozycji na rodzaj (`flow_draft.py:30`) nie sygnalizuje
    modelowi, że katalog jest niepełny; model może zaproponować `definitions` dla istniejącego
    już członka spoza limitu.
12. **Kruchość parsowania streamingu.** `draftStreamingSplit` wyciąga etykiety regexem z
    niekompletnego JSON-a (`chat.js:1886-1888`); przy nietypowym formatowaniu pigułki etykiet
    mogą być błędne/brakować, co utrudnia ocenę draftu „na żywo".

---

## 3) Docelowy proces

Zasada: **diagram powstaje dwukrotnie** — najpierw jako *model semantyczny* (JSON), potem jako
*prezentacja* (układ), a między nimi stoi **deterministyczna walidacja i podgląd**, których wynik
może wrócić do modelu jako ustrukturyzowana lista poprawek. Zapis następuje dopiero po akceptacji
przez użytkownika widoku, który jest identyczny z tym, co zobaczy w edytorze.

```
Użytkownik (cel, opcjonalny szablon)
        │
        ▼
[1] Analiza celu ── model klasyfikuje kształt: łańcuch / rozgałęzienie / pętla / fan-out
        │            (jawna decyzja w prompcie, nie domniemanie)
        ▼
[2] Projekt grafu ── model zwraca JSON wg kontraktu v2 (kinds, etykiety, output_schema,
        │            cases+default, inputs, grupy) + krótki „Plan: …" i założeń
        ▼
[3] Walidacja deterministyczna (klient, wspólny rdzeń z serwerem)
        │   L0 schema → L1 referencje → L2 graf (order.py) → L3 szablony/regulary
        │   → L4 jakość układu → L5 lint semantyczny
        ├── błędy ──► [4] Pętla naprawy: ustrukturyzowana lista problemów wraca
        │              do modelu (maks. 2–3 rundy), zachowywany najlepszy draft
        └── OK ──► [5] Podgląd diagramu w karcie (ten sam renderer co edytor)
                      + lista kroków + linty ostrzegawcze (nie blokujące)
        ▼
[6] Akceptacja użytkownika (ew. „Tidy" jako operacje z podglądem i cofnięciem)
        ▼
[7] Zapis JEDNĄ ścieżką walidowaną (apply zawsze, nawet bez definitions)
        ▼
[8] Edytor: zapisany układ jako punkt startowy; metryki jakości zapisywane do logu
```

Kluczowe różnice wobec stanu obecnego: wybór kształtu i układu jest **jawny i uzasadniony**,
podgląd diagramu pojawia się **przed** zapisem, walidacja jest **symetryczna i bez cichej utraty
danych**, a poprawki są **iteracyjne i mierzone**, a nie zależne od jednej próby modelu.

---

## 4) Proponowane ulepszenia

### 4.1 Wybór typu / kształtu diagramu (decyzja jawna, a nie przypadkowa)

- **Drzewo decyzji kształtu w kontrakcie promptu** (dodane do `catalog_section`):
  - sekwencyjny łańcuch — kroki zależne jedna po drugiej;
  - rozgałęzienie — niezależne podzadania jako równoległe gałęzie (brak krawędzi między nimi);
  - decyzja — wynik wcześniejszego kroku wybiera trasę (`decision` + `cases` + `default`);
  - pętla naprawcza — warunkowa krawędź powrotna przez `decision`, wszystkie węzły pętli z
    `max_iterations`;
  - fan-out — `foreach` dla tego samego flow po liście elementów;
  - adnotacja — `note` dla kontekstu dla człowieka (nigdy jako krok wykonywalny).
  Model ma w linii „Plan: …" oznaczyć wybrany kształt, a w założeniach uzasadnić wybór.
- **Uzupełnienie kontraktu o brakujące `kind`:** `foreach` i `note` do głównego promptu
  (zgodnie z `DRAFT_KIND_META` i `copilot.py:add_step`); ujednolicenie copilot `draft_flow`
  z kontraktem głównym (id zamiast nazw, pełny zestaw kindów, `output_schema`,
  `max_iterations`, limit 2–6 węzłów tylko jako sugestia, nie reguła).
- **Wybór strategii układu na podstawie kształtu i rozmiarów** (funkcja wyboru w kliencie,
  współdzielona z edytorem; parametry do strojenia na korpusie testowym):
  - ≤ 6 węzłów i płytki DAG → `layoutFlowGraph` `lr`, jeden pas;
  - głęboki łańcuch (np. > 8 warstw) → `bands: 'auto'` (serpentyna dopasowana do panełu);
  - szerokie rozgałęzienie (np. ≥ 4 węzły w jednej warstwie) lub obecność pętli → kandydat
    `autolayoutGraph`, z wyborem lepszego wyniku wg metryk z §4.3 (skrzyżowania, długość krawędzi);
  - `direction: 'tb'` tylko gdy panel jest węższy niż szerszy (jak już robi `mountFlowDiagram`)
    albo użytkownik wybierze w karcie.
  Wybór strategii ma być **widoczny** w karcie (np. „Układ: serpentyna, 3 pasy") i przełączalny.

### 4.2 Zasady treści diagramu (kontrakt v2)

- **Etykiety:** 2–5 słów, forma czasownik + obiekt („Scan ports", „Fix failures"); klucz
  `snake_case` w formie `czasownik_obiekt`; etykieta ≠ klucz; maks. długość dopasowana do karty
  węzła (210 px) — bez obcinania w podglądzie.
- **Jeden węzeł = jedna odpowiedzialność** (już w kontrakcie — wzmocnić przykładem „zły vs.
  dobry podział").
- **Prompt węzła agenta** w stałej strukturze: cel → wejścia (`{{ inputs.* }}`,
  `{{ nodes.*.output.* }}`) → kryterium ukończenia (weryfikowalne) → format wyjścia.
  `output_schema` **obowiązkowe**, gdy wynik konsumuje inny węzeł (obecnie: „whenever" — zamienić
  na regułę z lintem).
- **Wejścia jawne:** draft deklaruje listę `inputs` (nazwa + krótki opis), a nie tylko
  pojawiające się w promptach — karta pokazuje je jako checklistę do uzupełnienia przed pierwszym
  uruchomieniem.
- **Decyzje:** `cases` wyczerpujące + jawne `default`; `when` tylko po polach zadeklarowanych
  w `output_schema` poprzednika; etykiety cases krótkie slug-i, nie zablokowane słowa.
- **Approval** przed destrukcyjnymi/zewnętrznymi/kosztownymi krokami; **decision** tylko do
  routingu po danych — rozdzielić w kontrakcie (obecnie rozróżnienie jest tylko w copilot
  `add_step`).
- **Grupy:** dozwolone grupowanie spokrewnionych kroków (`groups` w JSON-ie draftu), tak aby
  karta i zapisany flow pokazywały ramki jak edytor.
- **Przykłady w kontrakcie:** jeden łańcuch (istniejący), jeden z decyzją, jedna pętla
  naprawcza, jedna gałąź równoległa — krótkie, strukturalne, bez treści dziedzinowej.
- **Sygnalizacja niepełnego katalogu:** gdy `catalog()` osiągnie limit 80, sekcja ma to jawnie
  oznaczyć („katalog obcięty — preferuj `definitions` tylko dla realnych luk" / albo podnieść
  limit po analizie rozmiaru promptu).

### 4.3 Walidacja i jakość układu (deterministyczna, przed zapisem)

- **Wspólny rdzeń walidacji** (funkcje czyste, testowalne w Node i Pythonie — wzorzec
  `test_diagram_js.py`): L0 schema JSON → L1 referencje (id/klucze, `map_keys`, `cases`) →
  L2 graf (ponowne użycie `conditional_cycle_problems` / `decision_problems` /
  `max_iterations_problems` z `order.py`) → L3 szablony i wyrażenia warunków
  (`flows/templates.py`) → L4 jakość układu → L5 lint semantyczny (obecny lint map + nowe:
  brak `output_schema` przy konsumowaniu, sieroty/niesięgalne węzły, duplikaty etykiet, zbyt
  długie etykiety, brak `default` w decyzji, pętla bez `max_iterations`).
- **Błędy blokujące vs. ostrzeżenia:** blokujące — L0–L3; ostrzegawcze — L4–L5. Karta pokazuje
  je z lokalizacją (numer kroku / krawędź), a zapis jest zablokowany tylko przy blokujących.
- **Metryki jakości układu (L4), liczone po wyliczeniu pozycji:** liczba skrzyżowań krawędzi,
  nakładki węzłów, maksymalna długość krawędzi / średnia długość, liczba krawędzi powrotnych
  (back-edges) i czy wszystkie są warunkowe, współczynnik dopasowania do proporcji panełu
  (zoom `fit`). Próg akceptacji (patrz §6) decyduje, czy układ przechodzi, czy kandydat
  `autolayout` jest lepszy.
- **Brak cichej utraty danych:** każda odrzucona krawędź/węzeł przy normalizacji generuje
  komunikat w karcie („pominięto krawędź X→Y: brak węzła Y") zamiast znikać.
- **Symetryczny zapis:** `POST /flows` z kontekstu draftu przechodzi tę samą walidację co
  `apply` (albo klient zawsze wysyła do `apply` z pustymi `definitions`). `POST
  /flows/{id}/validate` jest wywoływany po zapisie i jego wynik pokazywany na karcie.

### 4.4 Iteracyjna poprawa jakości

- **Pętla naprawy:** przy błędach blokujących klient (lub serwer) zwraca modelowi
  ustrukturyzowaną listę problemów (`[{kody, lokalizacja, opis, sugestia}]`) w kolejnej turze
  z tym samym kontraktem; maks. 2–3 rundy; zachowywany jest **najlepszy** draft wg liczby
  błędów blokujących, a użytkownik widzi diff między rundami (rozszerzenie istniejącego diff-u).
- **„Tidy" jako operacje walidowane:** każda transformacja po wykonaniu przechodzi ten sam
  lint i pokazuje podgląd przed/po (mini-diagram lub lista zmian); cofnięcie jednym kliknięciem.
  `parallel` ma opierać się na analizie zależności (`nodes.*` w promptach **oraz** warunkach
  krawędzi), nie tylko na dopasowaniu tekstowym.
- **Podgląd diagramu w karcie:** ponowne użycie `mountFlowDiagram` (lub lekka wersja read-only)
  z tym samym układem, który trafi do zapisu — użytkownik akceptuje to, co zobaczy w edytorze.
  Obok: lista kroków (jak dziś), metryki układu (np. „0 skrzyżowań · 7 kroków · układ: lr").
- **Streaming:** pigułki etykiet z częściowego JSON-a zastąpić (lub uzupełnić) szkicem grafu
  licytowanym z już sparsowanych węzłów/krawędzi; przy niekompletnym JSON-ie pokazywać stan
  „drafting…", nie zgadywać.

### 4.5 Prezentacja i dopasowanie

- Karta pokazuje: podgląd diagramu, listę kroków z kolejnością wykonania (z `execution_order`
  z `order.py` zamiast własnego `draftLevels`, który maskuje cykle), deklarowane `inputs`,
  ostrzeżenia z lokalizacją, strategię układu.
- Edytor po otwarciu zapisanego draftu startuje od zapisanego układu; zmiana układu pozostaje
  ręczna (jak dziś), ale karta draftu już pokazała, co użytkownik akceptuje.

---

## 5) Plan wdrożenia krok po kroku

> Każdy krok: cel → pliki → testy/wyjście. Kroki 1–3 można wykonać niezależnie; 4 wymaga 1;
> 5 wymaga 2 i 4; 6 wymaga 3. Żaden krok nie zmienia semantyki wykonawczej flow.

1. **Baseline i korpus testowy.** Zebrać zbiór 15–25 przykładowych draftów JSON (łańcuchy,
   rozgałęzienia, decyzje, pętle, fan-out, błędy celowe). Dodać harness Node dla
   `layoutFlowGraph`/`autolayoutGraph` wzorowany na `backend/tests/test_diagram_js.py`.
   *Pliki:* `backend/tests/test_diagram_js.py` (rozszerzenie), nowy katalog fixtures.
   *Wyjście:* mierzalne baseline'y: skrzyżowania, nakładki, `fit`-zoom, % draftów z błędami.
2. **Wspólny rdzeń walidacji klienta (L0–L3, L5).** Wyciągnąć walidację z `flows.py:611-653`
   i `order.py` do czystych funkcji; wersja JS w `chat.js` (lub osobny moduł
   `draft-validate.js`), wersja Pythona jako źródło prawdy dla `apply`. Zablokować zapis przy
   błędach blokujących, pokazać je w karcie z lokalizacją.
   *Pliki:* `backend/app/api/routes/flows.py`, `backend/app/flows/order.py`,
   `backend/app/static/js/views/chat.js` (+ ewentualnie nowy moduł JS).
   *Wyjście:* testy jednostkowe Pythona i Node; karta pokazuje błędy przed zapisem.
3. **Kontrakt promptu v2.** Drzewo decyzji kształtu, `foreach`/`note`, reguły etykiet/promptów,
   obowiązkowe `output_schema`, `inputs` deklarowane, `groups`, 4 przykłady, sygnalizacja
   obciętego katalogu. Ujednolicić copilot `draft_flow` z kontraktem głównym.
   *Pliki:* `backend/app/services/flow_draft.py`, `backend/app/services/copilot.py`,
   `backend/app/chat_prompts_seed.json`.
   *Wyjście:* testy kontraktu w `backend/tests/test_flow_draft.py` (obecny wzorzec
   `test_catalog_section_instructs_shared_maps`).
4. **Podgląd diagramu w karcie + wybór strategii układu.** Wyliczać pozycje przy renderze karty
   (nie dopiero przy zapisie), rysować podgląd `mountFlowDiagram` w trybie read-only, dobierać
   strategię wg §4.1, liczyć metryki L4 i wybierać lepszy kandydat. Zapis używa tych samych
   pozycji (usunąć duplikację `layoutFlowGraph` w `draft-save` i `saveCopilotDraft`).
   *Pliki:* `backend/app/static/js/views/chat.js`, `backend/app/static/js/views/flow-diagram.js`.
   *Wyjście:* testy Node dla wyboru strategii i metryk L4 na korpusie z kroku 1.
5. **Symetryczny, bezstratny zapis.** Klient zawsze przez `apply` (z pustymi `definitions`)
   albo `POST /flows` z walidacją; raportowanie odrzuconych elementów zamiast cichego filtru;
   po zapisie wywołanie `validate` i pokazanie wyniku na karcie.
   *Pliki:* `backend/app/static/js/views/chat.js`, `backend/app/api/routes/flows.py`,
   `backend/app/api/routes/schemas.py` (jeśli potrzebny raport).
   *Wyjście:* testy integracyjne w `backend/tests/test_flow_draft.py`.
6. **Pętla naprawy i „Tidy" z podglądem.** Ustrukturyzowane problemy z powrotem do modelu
   (maks. 2–3 rundy, zachowanie najlepszego draftu), transformacje z walidacją i cofnięciem.
   *Pliki:* `backend/app/static/js/views/chat.js`, `backend/app/api/routes/sessions.py`
   (jeśli potrzebna tura naprawcza), `backend/app/services/flow_draft.py`.
   *Wyjście:* testy transformacji i symulacji rund naprawczych na korpusie.
7. **Metryki i telemetria jakości.** Zapis do logu (bez treści promptów): strategia układu,
   metryki L4, liczba rund naprawy, wynik walidacji, czy użytkownik zaakceptował pierwszy
   draft. Przegląd miesięczny progu akceptacji.
   *Pliki:* `backend/app/api/routes/flows.py` (log), panel/widok — opcjonalnie.
   *Wyjście:* raport baseline vs. po wdrożeniu na korpusie i w użyciu.
8. **Weryfikacja końcowa.** Smoke testy UI (Playwright, wzorzec `tests/ui_smoke.py`) dla:
   karta z podglądem, pętla naprawy, zapis bez `definitions`, `foreach`/`note` w kontrakcie.
   Aktualizacja `CHANGELOG.md` i dokumentacji w `README.md`.

---

## 6) Kryteria akceptacji i metryki jakości

### 6.1 Kryteria akceptacji (funkcjonalne)

- [ ] Karta draftu pokazuje **diagram** (ten sam układ, który zostanie zapisany) przed zapisem,
      obok listy kroków.
- [ ] Zapis draftu bez `definitions` przechodzi tę samą walidację co z `definitions`; żaden
      zapis nie odrzuca cicho węzłów/krawędzi — każde pominięcie ma komunikat.
- [ ] Kontrakt promptu wymienia wszystkie obsługiwane `kind` (w tym `foreach`, `note`) i zawiera
      drzewo decyzji kształtu; copilot `draft_flow` używa tych samych reguł i id (nie nazw).
- [ ] Błędy blokujące (L0–L3) uniemożliwiają zapis i są pokazane z lokalizacją; ostrzeżenia
      (L4–L5) nie blokują, ale są widoczne.
- [ ] Przy błędzie walidacji użytkownik może uruchomić rundę naprawy; system zachowuje najlepszy
      draft i pokazuje diff między rundami.
- [ ] Transformacje „Tidy" przechodzą walidację po wykonaniu i mają podgląd + cofnięcie.
- [ ] Wszystkie testy z §5 (Node dla układu/walidacji, Python dla kontraktu i zapisu) przechodzą;
      istniejące testy (`test_flow_draft.py`, `test_diagram_js.py`) nie regresują.

### 6.2 Metryki jakości (na korpusie z kroku 1 i w metrykach §5.7)

| Metryka | Cel (początkowy) | Jak mierzyć |
|---|---|---|
| Drafty parsowalne z pierwszej próby | ≥ 95% | korpus + logi tur draftowych |
| Drafty przechodzące walidację blokującą z pierwszej próby | ≥ 80% | walidacja L0–L3 |
| Drafty zapisane bez rundy naprawy | ≥ 70% | licznik rund naprawy |
| Skrzyżowania krawędzi (≤ 15 węzłów) | 0 w ≥ 90% przypadków | metryka L4 |
| Nakładki węzłów | 0 (twardy wymóg) | metryka L4 |
| Krawędzie powrotne warunkowe | 100% | metryka L4 + `conditional_cycle_problems` |
| Dopasowanie do panelu (`fit`-zoom ≥ 0,6) | ≥ 90% przypadków | metryka L4 |
| Etykiety w limicie (2–5 słów) | ≥ 95% węzłów | lint L5 |
| `output_schema` przy konsumowaniu wyniku | 100% | lint L5 |
| Decyzje z `default` | 100% | lint L5 |
| Czas od wysłania celu do zapisu draftu | mediana ↓ o ≥ 30% vs. baseline | telemetria §5.7 |
| Odrzucenia ręczne w edytorze po zapisie (zmiana układu) | ↓ vs. baseline | telemetria §5.7 |

### 6.3 Kryterium „gotowe do wdrożenia"

Wdrożenie uznajemy za zakończone, gdy: (a) wszystkie kryteria z §6.1 są zaznaczone, (b) metryki
z §6.2 osiągają progi na korpusie testowym, (c) smoke testy UI przechodzą, a (d) `CHANGELOG.md`
i `README.md` opisują nowy proces. Progi z §6.2 są początkowe — po pierwszym miesiącu użycia
należy je zweryfikować na rzeczywistych danych i dopasować (zapisane w §5.7).
