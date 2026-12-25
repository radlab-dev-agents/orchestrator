# Plan: zmiana nazwy „Copilot" (pomoc modelowa) na „Helper"

> **Status:** plan — **nie wdrożono jeszcze żadnych zmian w kodzie.**
> **Data planu:** 2026-12-25.
> **Decyzja językowa:** nazwa UI pozostaje angielska (`Helper` / `Helper model`),
> zgodnie z resztą interfejsu. Plany i komentarze w repo są po polsku.

---

## 1) Tło i decyzja

W aplikacji nazwa **Copilot** oznacza dziś dwie różne rzeczy:

| Co | Gdzie | Czym jest |
|---|---|---|
| **Copilot CLI** | `backend/app/engines/copilot.py:80-81` (`name = "copilot"`, `label = "Copilot CLI"`), rejestracja w `backend/app/engines/registry.py:21` | Prawdziwy silnik agenta (CLI GitHuba). **Nie ruszać.** |
| Pomoc „na żądanie" | `backend/app/services/copilot.py` (docstring `:1-11`), `backend/app/api/routes/copilot.py`, `backend/app/static/js/copilot.js` | Goły model providera: jednorazowe dopowiedzenia przez `stream_chat_events`, bez zapisanej rozmowy, bez narzędzi, bez wykonywania czegokolwiek. Tylko pomoc/wyświetlanie. |

Konsekwencja: karta w Settings nazywa się „Copilot (model-side help)",
a opis pod spodem już poprawnie mówi „A bare model — not an agent"
(`backend/app/static/js/views/settings.js:194-200`). Tytuł kłóci się z własnym
opisem i z silnikiem agenta o tej samej nazwie.

### Wybrana nazwa: **Helper** / **Helper model**

- Krótka, opisowa, niepersonifikowana — nie sugeruje towarzysza ani agenta.
- Pokrywa cały zakres: przepisywanie, tłumaczenie, wyjaśnianie, streszczenie,
  szkicowanie flow, sugestie kroków (15 przełączników w `FEATURE_KEYS`,
  `backend/app/services/copilot.py:709-718`).
- Dopasowuje się do istniejącego podtytułu karty: „Optional helper model for
  chats and flows" (`settings.js:194`).

### Odrzucone alternatywy

| Kandydat | Dlaczego nie |
|---|---|
| `Assistant` | Brzmi jak agent; to właśnie mylenie, którego chcemy uniknąć. |
| `Sidekick` / `Wingman` | Personifikacja; sugeruje stałą, towarzyszącą obecność, a pomoc jest bezstanowa. |
| `Automation` / „automatyzacja" | Tylko 3 z 15 przełączników są automatyczne (`suggest_next`, `explain_errors`, `auto_titles`); reszta to przyciski na żądanie. |
| `Advisor` | Nie obejmuje generowania/przepisywania/szkicowania. |
| `Instant help` / `Quick help` | Awkwardne jako nazwa modelu/ustawienia. |
| `Drafting helper`, `Ghostwriter`, `Scribe` | Za wąskie — to nie tylko szkice. |

---

## 2) Zasady nazewnictwa (obowiązują obie fazy)

1. **Widoczne dla użytkownika** → `Helper` / `Helper model` (tytuły, tooltipsy,
   toasty, busy labels, komunikaty błędów, prompt systemowy, komentarze w UI).
2. **Identyfikatory wewnętrzne** → bez zmiany w fazie 1; zmiana tylko w fazie 2,
   z migracją (patrz §5).
3. **Silnik Copilot CLI** (`engines/copilot.py`, `registry.py`, `test_engines.py`)
   → nigdy nie dotykać. Wyszukiwanie po `copilot` musi być zawsze filtrowane
   przez ten wyjątek.
4. **Wielkość liter:** UI — `Helper`; kod wewnętrzny (po fazie 2) — `helper`.

### Słownik zamian (faza 1)

| Przed | Po |
|---|---|
| `Copilot (model-side help)` | `Helper model` |
| `Copilot is working…` | `Helper is working…` |
| `Copilot: rewrite this instruction` | `Helper: rewrite this instruction` |
| `Copilot named/described the flow` | `Helper named/described the flow` |
| `Settings → Copilot` | `Settings → Helper model` |
| `— none (copilot off) —` | `— none (helper off) —` |
| `Save copilot settings` / `Copilot settings saved` | `Save helper settings` / `Helper settings saved` |
| `Copilot is not configured — pick a provider and model in Settings → Copilot` | `Helper is not configured — pick a provider and model in Settings → Helper model` |
| `You are Copilot, a built-in assistant…` (`services/copilot.py:23`) | `You are Helper, a built-in helper inside Agent Orchestrator…` |
| `no copilot buttons appear anywhere` | `no helper buttons appear anywhere` |
| `Next steps (copilot)`, `Session summary (copilot)` | `Next steps (helper)`, `Session summary (helper)` |
| `Copilot — what likely went wrong` | `Helper — what likely went wrong` |
| `Copilot is looking at what went wrong…` | `Helper is looking at what went wrong…` |

---

## 3) Faza 1 — tylko warstwa widoczna (bez ryzyka dla danych)

**Cel:** użytkownik widzi wszędzie „Helper", a żaden identyfikator wewnętrzny,
trasa API ani klucz zapisanych ustawień się nie zmienia. Zero migracji.
Wykonana jako jeden commit.

### Kolejność prac

1. **Backend — komunikaty i prompt** (`backend/app/services/copilot.py`):
   - `_BASE` (`:23`) — nowa tożsamość modelu (patrz słownik).
   - Komunikaty `CopilotNotConfigured` (`:752-762`) i komentarze docstringa
     (`:1-11`) — „Copilot" → „Helper"/„helper".
   - Błędy `unknown copilot kind` (`:810`, `:815`) — opcjonalnie „unknown helper
     kind"; to komunikat API, ale nie jest wyświetlany surowo w UI, więc zmiana
     jest bezpieczna (testy ich nie asertują — zweryfikować `rg` przed zmianą).
   - **Bez zmian:** `KEY = "copilot"` (`:21`), nazwy funkcji, `FEATURE_KEYS`,
     wyjątki `CopilotNotConfigured`/`CopilotBadRequest`.
2. **Backend — trasy i schematy:**
   - `backend/app/api/routes/copilot.py`: docstring `:1`, komunikat
     `"the copilot provider does not exist"` (`:62`). **Bez zmian:** ścieżki
     `/copilot/*`, nazwy funkcji, `_log(db, "copilot_settings.changed", …)` (`:64`),
     metadane `{"via": "copilot-add-step"}` (`:319`, `:364`).
   - `backend/app/api/routes/schemas.py:260-312`: komentarze `Settings → Copilot`
     (`:268`). **Bez zmian:** klasy `CopilotSettingsIn`, `CopilotCompleteIn`,
     `CopilotApplyStepIn`.
3. **Frontend — Settings** (`backend/app/static/js/views/settings.js`):
   - Tytuł karty `:195`, intro `:200`, opcje `:205`, toasty `:292`, `:308`, `:311`,
     komentarz `:4` (import), nagłówek funkcji `:182` (komentarz).
   - **Bez zmian:** `id="copilot-card"`, `data-settings-card="copilot"`,
     `id="copilot-provider|effort|model|system|fetch-models"`,
     `data-copilot-feature`, `saveCopilotSettings`, `fillCopilotModels`,
     `copilotSummary`, `PATCH /api/copilot/settings`.
4. **Frontend — moduł pomocniczy** (`backend/app/static/js/copilot.js`):
   komentarze `:1-4` i docstringi funkcji (`copilotSettings`, `copilotOn`,
   `copilotFeature`, `copilotStream`, `copilotComplete`). **Bez zmian:**
   nazwy eksportów i ścieżki `/api/copilot/*`.
5. **Frontend — czat** (`backend/app/static/js/views/chat.js`, ~144 trafienia):
   wszystkie widoczne stringi z §2 (tooltipsy `:746`, `:779`, `:796-800`,
   busy label `:1392`, tytuły modali `:1399`, `:1446`, karta błędów `:1561`,
   `:1643`, tekst pomocy `:1477-1478`, `:1510`), komentarze `:42`, `:1300-1302`.
   **Bez zmian:** `loadCopilot()`, identyfikatory DOM, klucze `localStorage`.
6. **Frontend — flow** (`backend/app/static/js/views/flow-canvas.js`,
   `backend/app/static/js/views/flows.js`): toasty `:710-734` w `flows.js`,
   tytuły/tooltipsy w `flow-canvas.js`. **Bez zmian:** `loadCopilot()`,
   klasy CSS `.copilot-*`.
7. **CSS** (`backend/app/static/css/style.css:297-316`): **bez zmian w fazie 1**
   (klasy `.copilot-*` są wewnętrzne; zmiana tylko w fazie 2).
8. **Testy** (`backend/tests/test_copilot.py`): **bez zmian**, chyba że któryś
   asercjonuje komunikat użytkownika — wtedy zaktualizować tylko tę asercję.
   Nazwa pliku i importy zostają.

### Weryfikacja fazy 1

- `rg -n -i 'copilot' backend/app/static/js backend/app/services/copilot.py backend/app/api/routes/copilot.py`
  — po fazie 1 pozostałe trafienia to wyłącznie identyfikatory wewnętrzne,
  komentarze techniczne i silnik CLI (wykluczyć `engines/`).
- `cd backend && python -m pytest tests/test_copilot.py -q`
- `ruff check backend/app backend/tests` (konfiguracja w `pyproject.toml`).
- `node --check` dla każdego zmienionego pliku JS.
- Smoke ręczny: Settings → karta „Helper model" (zapis, fetch modeli,
  przełączniki), czat (rewrite/expand/translate, explain, summary, draft),
  flow (naming/description/add-step), brak providera → komunikat o Helperze.
- Wpis w `CHANGELOG.md` pod `[Unreleased]` (sekcja `Changed`), zgodnie ze
  stylem ostatnich wpisów.

---

## 4) Faza 2 — pełny rename wewnętrzny (tylko za wyraźną zgodą)

**Cel:** zlikwidować też nazwy wewnętrzne: pliki, trasy, klucz ustawień,
schematy, klasy CSS, identyfikatory DOM. **Nie wykonywać razem z fazą 1** —
osobny commit/branch, osobna decyzja. Ryzyko: zapisane ustawienia, skrypty
zewnętrzne uderzające w `/api/copilot/*`.

### Katalog zmian

| Obiekt | Przed | Po |
|---|---|---|
| Plik serwisu | `backend/app/services/copilot.py` | `backend/app/services/helper.py` |
| Plik tras | `backend/app/api/routes/copilot.py` | `backend/app/api/routes/helper.py` |
| Moduł JS | `backend/app/static/js/copilot.js` | `backend/app/static/js/helper.js` |
| Trasy API | `/api/copilot/settings`, `/stream`, `/complete`, `/add-step/apply` | `/api/helper/…` (ten sam kształt payloadu) |
| Klucz ustawień | `AppSetting` `KEY = "copilot"` | `KEY = "helper"` — **z migracją** (poniżej) |
| Schematy | `CopilotSettingsIn`, `CopilotCompleteIn`, `CopilotApplyStepIn` | `HelperSettingsIn`, `HelperCompleteIn`, `HelperApplyStepIn` |
| Wyjątki | `CopilotNotConfigured`, `CopilotBadRequest` | `HelperNotConfigured`, `HelperBadRequest` |
| Funkcje JS | `loadCopilot`, `copilotStream`, `copilotOn`, … | `loadHelper`, `helperStream`, `helperOn`, … |
| DOM / CSS | `id="copilot-*"`, `.copilot-*`, `data-copilot-feature` | `id="helper-*"`, `.helper-*`, `data-helper-feature` |
| Karta Settings | `data-settings-card="copilot"`, `id="copilot-card"` | `data-settings-card="helper"`, `id="helper-card"` |
| Audit log | akcja `copilot_settings.changed`, entity `copilot` (`routes/copilot.py:64`) | `helper_settings.changed`, entity `helper` |
| Metadane wersji | `{"via": "copilot-add-step"}` (`:319`, `:364`) | `{"via": "helper-add-step"}` |
| Testy | `backend/tests/test_copilot.py` | `backend/tests/test_helper.py` |
| Importy | `from app.api.routes import copilot`, `from app.services import copilot`, `from . import copilot` (`routes/__init__.py:23,53`) | analogiczne `helper` |

### Migracja klucza ustawień (krytyczna)

1. `get_settings`/`set_settings` czytają najpierw `KEY = "helper"`; gdy brak,
   **fallback do starego klucza `"copilot"`** i przepisanie wartości pod nowy
   klucz (lazy migration przy pierwszym odczycie — bez osobnego skryptu,
   działa też na istniejących bazach).
2. Stary wiersz `"copilot"` usuwać dopiero po udanym zapisie pod `"helper"`
   (albo zostawić go jako martwy do następnej wersji — zdecydować przed
   wdrożeniem; bezpieczniej: usuwać przy pierwszym udanym zapisie).
3. Fallback zachować przez co najmniej jedno wydanie; dopiero potem usunąć
   odczyt starego klucza (osobny commit).
4. Testy: round-trip nowych ustawień, migracja starego wiersza (seed
   `AppSetting(key="copilot", …)` → `get_settings` zwraca dane i tworzy
   wiersz `"helper"`), zapis nadpisujący stary klucz.

### Alias tras (do decyzji)

- Opcja A (zalecana): stare `/api/copilot/*` jako cienki alias na nowe
  handlery przez jedno wydanie, potem usunięcie. Chroni skrypty zewnętrzne.
- Opcja B: twardy przełom — tylko `/api/helper/*`. Akceptowalne, jeśli API
  jest wyłącznie wewnętrzne (brak udokumentowanych integracji w README).

### Pozostałe ryzyka fazy 2

- `localStorage` klucza zwiniętych kart Settings (`SETTINGS_COLLAPSED_KEY`,
  `settings.js:316-392`): mapa przechowuje klucz karty `"copilot"` — po
  zmianie na `"helper"` karta po prostu stanie się „niezwinięta" (brak wpisu),
  co jest nieszkodliwe, ale warto o tym wiedzieć. Opcjonalnie: przy renderze
  Settings przenieść wpis `"copilot"` → `"helper"` w mapie, jeśli istnieje.
- Wyszukiwarki po historii: `git log -S copilot` przestaje działać na pomoc —
  dodać do CHANGELOG/planu notatkę, że historia pomocy to `helper` od wersji X.
- Żaden z plików silnika CLI nie może zostać zmieniony przez globalne
  zamiany (`sed`-owanie całego repo jest zakazane — edycja plik po pliku,
  z kontrolą diffu).

### Weryfikacja fazy 2

- `rg -n -i 'copilot' backend/ --glob '!engines/**' --glob '!**/__pycache__/**'`
  → zero trafień poza świadomie zachowanym aliasem (jeśli Opcja A) i
  komentarzami historycznymi.
- `python -m pytest tests/test_helper.py tests/test_engines.py -q`
  (drugi plik pilnuje, że silnik CLI nie ucierpiał).
- Pełny `pytest` + `ruff check`, `node --check` dla zmienionych JS.
- Smoke ręczny identyczny jak w fazie 1, dodatkowo: baza z ustawieniami
  zapisanymi przed fazą 2 (provider + model + przełączniki) — po upgrade
  karta Helper model pokazuje te same wartości bez ręcznej konfiguracji.
- Wpis w `CHANGELOG.md` (`Changed`) z notatką o zmianie tras API i migracji
  klucza ustawień.

---

## 5) Kryteria akceptacji (faza 1)

- [ ] Nigdzie w UI nie występuje słowo „Copilot" poza kartą silnika
      „Copilot CLI" w Settings → Engines.
- [ ] Wszystkie komunikaty błędów i toasty mówią o Helperze.
- [ ] `test_copilot.py`, `ruff`, `node --check` zielone; smoke ręczny OK.
- [ ] Żadna trasa API, klucz ustawień ani identyfikator wewnętrzny się nie
      zmienił (diff nie dotyka `KEY`, ścieżek `/copilot/*`, nazw funkcji).
- [ ] Wpis w `CHANGELOG.md`.

## 6) Poza zakresem

- Zmiana zachowań, promptów funkcjonalnych (`INSTRUCTIONS`) poza `_BASE`,
  dodawanie nowych przełączników czy funkcji pomocy.
- Zmiana nazwy silnika Copilot CLI ani jego klucza `"copilot"`.
- Przekład UI na język polski — nazwa „Helper" zostaje angielska.

## 7) Otwarte pytania przed fazą 2

1. Alias tras `/api/copilot/*` (Opcja A) czy twardy przełom (Opcja B)?
2. Usuwać stary wiersz `AppSetting("copilot")` przy migracji, czy zostawić
   do następnej wersji?
3. Czy migrować wpis zwiniętej karty w `localStorage`, czy zaakceptować
   reset zwinięcia?
