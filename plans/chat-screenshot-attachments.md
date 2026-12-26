# Załączanie screenshotów i plików do czatu sesji (paste Ctrl+V / drag&drop)

> Status: **zaimplementowane (fazy 0–4), poza fazą 5.** Data planu: 2026-12-25, implementacja: 2026-12-26.
> Zakres: czat sesji (`backend/app/static/js/views/chat.js`) + minimalny backend (walidacja magic bytes,
> endpoint podglądu staged, domyślny prompt dla turnów tylko z załącznikami, cleanup orphanów).
> Język planu: polski. Teksty UI po angielsku (zgodnie z istniejącym kodem).

## 1. Problem i cel

Użytkownik robi screenshot (np. `PrintScreen` / Snipping Tool / macOS `Cmd+Shift+4`) i chce
wkleić go **bezpośrednio do czatu** (`Ctrl+V` / `Cmd+V`) — tak jak w Slacku, Discordzie czy
Claude.ai — zamiast najpierw zapisywać plik na dysku i wybierać go przez picker.
Dodatkowo: przeciąganie plików na kompozytor (drag&drop) i podgląd załączonych obrazów
przed wysłaniem oraz w historii czatu.

Efekt docelowy:

- wklejony obraz ze schowka staje się załącznikiem bieżącego turna (miniatura + nazwa),
- po wysłaniu silnik widzi plik w katalogu pracy i może go odczytać (`Read`),
- w transkrypcie widać miniatury wysłanych obrazów (klik = powiększenie / pobranie),
- picker i załączanie katalogów działają jak dziś; paste/drop to tylko nowe źródła plików.

## 2. Stan obecny (co już istnieje — nie budujemy od zera)

### 2.1 Backend — staging upload istnieje

- `POST /sessions/{session_id}/uploads` — `backend/app/api/routes/sessions.py:268-315`.
  Multipart, jeden plik na request, limit **20 MiB**, zapis jako `{uuid10}-{name}` pod
  `data/uploads/{session_id}/` (`settings.uploads_dir`, `backend/app/config.py`).
  Bramka `takes_files(agent)` → capability `ingest`; `safe_name`/`safe_upload_path`
  (brak path traversal), sidecar `.meta` dla podkatalogów (`remember_upload_dir`).
- `POST /sessions/{session_id}/turns` — `sessions.py:336+`. Przyjmuje `attachment_ids`,
  waliduje: ≤ `MAX_ATTACHMENTS` (500), istnienie, capability ingest, odrzuca
  `agent.runner_id` (maszyny zdalne — brak wsparcia). Tworzy `Artifact(kind="attachment",
  meta={name, folder, subdir, size})` i dokleja do promptu `attachment_hints`
  (`[attachment] <ścieżka>`).
- `backend/app/services/capabilities.py`: `MAX_UPLOAD_BYTES = 20 MiB` (linia 50),
  `MAX_ATTACHMENTS = 500`, `MAX_UPLOAD_DEPTH = 20`; capability `ingest: {folder}`;
  `deliver_attachments(turn_id, cwd, prompt)` (linia 488) — kopiuje staged pliki do
  katalogu pracy/worktree w momencie uruchomienia turna, re-entrant, bezpieczne kolizje
  (`free_name`), zamienia queue-time hinty na prawdziwe ścieżki.
- Dostawa jest **plikowa, nie multimodalna**: silniki dostają tekstowy prompt + pliki w `cwd`
  do odczytania (Claude: `claude -p --output-format stream-json`, Codex:
  `codex exec --json resume`, demo/custom). Weryfikacja: `rg -i "vision|multimodal"
  backend/app/engines/` — brak obsługi obrazów jako natywnego inputu.
- `backend/app/models.py`: `Artifact` (linia 254: `turn_id, kind, path, meta(JSON)`),
  `Turn` (linia 161: `prompt, status queued|running|..., working_dir, worktree_path, ...`).
- `backend/app/services/turn_files.py` + `backend/app/api/routes/turn_files.py` — serwują
  pliki wymienione w odpowiedziach; `IMAGE_TYPES = png/jpg/jpeg/gif/webp` (bez SVG —
  ryzyko skryptów), korzenie ograniczone do katalogów turna. Uwaga: staged pliki
  (przed wysłaniem) **nie** należą do tych korzeni — potrzebny osobny podgląd (pkt 4.2).
- Usunięcie sesji już czyści staging: `shutil.rmtree(upload_root()/session_id)`.
- Systemy **nie** mylić z tym: `services/agent_files.py` (trwałe załączniki agenta/flow),
  `services/run_files.py` (pliki dialogu Run flow).

### 2.2 Frontend — picker istnieje, brakuje paste/drop/podglądu

- `backend/app/static/js/views/chat.js`: `state.attachments` / `state.uploading` (~linia 526);
  `attachChipsHtml` / `attachFiles` (~linie 99-162) — upload przez `api.js` `upload()`
  (multipart, `X-App-Token`) do `/api/sessions/{id}/uploads`, chipy nad textarea, usuwanie,
  równoległe workery (4), limit `MAX_FILES`, pomijanie `.git`/`node_modules`/`.venv`.
- Kompozytor (~linie 756-803): `#prompt` textarea (Enter = wyślij, Shift+Enter = newline),
  `#btn-attach` + ukryty `#attach-input[multiple]`, `#btn-attach-dir` + `webkitdirectory` —
  renderowane **tylko gdy `caps.ingest`**. Handler wysyłki (~linie 3399-3431) blokuje
  wysyłkę przy `uploading`, wysyła `attachment_ids`, czyści stan. `attachChipsForTurn`
  (~linia 223) renderuje chipy załączników w transkrypcie z `turn.artifacts`.
- CSS kompozytora: `backend/app/static/css/style.css:578-594` (`.composer`, `.composer-dock`).
- **Luka (przedmiot planu):** brak handlera `paste`, brak drag&drop, brak miniaturek/
  podglądu, brak lightboxa/pobrania wysłanych obrazów, brak obsługi wklejania podczas pisania.

## 3. Decyzje (zablokowane na etapie planowania)

1. **Zero nowego systemu uploadu.** Paste/drop produkują obiekty `File`, które trafiają
   do istniejącego `attachFiles` → `POST /sessions/{id}/uploads` → `attachment_ids` →
   `Artifact(kind="attachment")` → `deliver_attachments`. Jedna ścieżka, jeden limit, jeden audyt.
2. **Screenshot = plik w workspace + hint `[attachment]`**, nie natywny vision/multimodal.
   To działa dla każdego silnika bez zmian w `backend/app/engines/*`. Natywny vision to
   osobna, późniejsza faza (6) wymagająca weryfikacji per-silnik.
3. **Bramka `capabilities.ingest` jak picker** — paste/drop nieaktywne bez ingest;
   odrzucenie maszyn zdalnych (`runner_id`) dziedziczone z `/turns`.
4. **Faza 1 tylko czat sesji** (`chat.js`). Provider "Chats" (`provider_chats.py` —
   czysty model bez plików) i pliki Run flow — poza zakresem, jako pytania otwarte (pkt 7).
5. **Teksty UI po angielsku**, plan i komentarze po polsku (jak reszta repo).

## 4. Specyfikacja UX

### 4.1 Wklejanie ze schowka (Ctrl+V / Cmd+V) — główna funkcja

- Handler `paste` na `#prompt` (i ewentualnie na całym `.composer-dock`, decyzja w fazie 0).
  Czytaj `event.clipboardData.items`; bierz tylko typy `image/*` (`getAsFile()`).
- Wklejanie **tekstu działa jak dziś** — handler ignoruje schowki bez obrazów (bez
  `preventDefault`). Jeśli schowek ma obraz **i** tekst: bierzemy obraz, tekst pomijamy
  (lub wklejamy tekst, jeśli obraz się nie udał — decyzja w fazie 0, rekomendacja: obraz
  wygrywa, toast informacyjny).
- Wielokrotne obrazy w jednym wklejeniu: wszystkie trafiają do kolejki uploadu.
- Nazewnictwo: schowek zwykle daje `image.png` / pustą nazwę → generuj
  `screenshot-YYYYMMDD-HHMMSS.png` (przyrostek `-2`, `-3` przy kolizji w bieżącej kolejce).
  Zachowuj rozszerzenie zgodne z MIME (`image/jpeg` → `.jpg`, `image/webp` → `.webp`,
  `image/gif` → `.gif`; nieznane → `.png`).
- Po wklejeniu: obraz pojawia się jako miniatura w `#attach-chips` z spinnerem uploadu;
  fokus wraca do `#prompt`; toast `Screenshot attached`.
- Wklejanie, gdy `uploading > 0`: dozwolone — kolejkuje się za bieżącym uploadem.

### 4.2 Podgląd przed wysłaniem

- Chip dla obrazów: miniatura (64×64, `object-fit: cover`) zamiast ikony; nazwa + rozmiar;
  przycisk ✕ (jak dziś). Kliknięcie miniatury → podgląd w modalu (lightbox) z nazwą,
  rozmiarem i przyciskiem `Download`.
- Źródło miniatury: `URL.createObjectURL(file)` przed uploadem (lokalnie, bez backendu);
  po uploadzie — endpoint podglądu staged pliku (pkt 5.2), bo `turn_files` nie obejmuje
  stagingu. Po usunięciu chipa: `URL.revokeObjectURL`.
- Nieobrazowe załączniki: chip jak dziś (ikona + nazwa), bez miniatury.

### 4.3 Drag & drop

- Obszar: cały pane czatu / `.composer-dock`. `dragover` → overlay `Drop files to attach`
  (półprzezroczysty, nie blokujący klawiatury); `dragleave`/`drop` → ukryj.
- `drop`: `event.dataTransfer.files` → ten sam `attachFiles` (w tym katalogi — przez
  `webkitGetAsEntry`, jeśli dostępny; w przeciwnym razie tylko pliki).
- `preventDefault` na `dragover`/`drop` na poziomie okna, żeby przeglądarka nie otwierała
  pliku poza aplikacją.
- Drop przy `!caps.ingest`: overlay nie pojawia się; drop ignorowany (toast
  `This agent cannot take files`).

### 4.4 Picker — doprecyzowanie (mała zmiana, nie refaktor)

- `#attach-input` z `accept` rozszerzonym o obrazy? (Obecnie brak `accept` — świadomie,
  bo picker przyjmuje wszystko; zostawić bez `accept`, zmiana niepotrzebna.)
- Hint pod kompozytorem: gdy `caps.ingest`, dopisać `Paste (Ctrl+V) a screenshot or drop files`.
  Miejsce: `#composer-hint` (`style.css:591`).

### 4.5 Wysyłka i transkrypcja

- Wysyłka tylko z załącznikami (pusty prompt + ≥1 załącznik): **dozwolona** — prompt
  techniczny generowany serwerowo (np. `Please look at the attached file(s).`) albo
  wymaganie niepustego promptu? Decyzja w fazie 0; rekomendacja: dozwolona, z domyślnym
  tekstem, żeby screenshot sam w sobie był kompletną wiadomością.
- Po wysłaniu: chipy w transkrypcie (`attachChipsForTurn`) — dla obrazów miniatury
  (64×64) z lightboxem i `Download`; dla plików chip jak dziś. Źródło: `turn_files`
  (po `deliver_attachments` plik leży w katalogu turna) — zweryfikować, że `Artifact`
  attachmentów jest tam eksponowany z `meta.is_image` / rozszerzeniem.
- Queued turn: załączniki trwają po reloadzie strony (są w `turn.artifacts`) — już działa;
  zweryfikować, że miniatury queued turnów renderują się tak samo jak wysłanych.

### 4.6 Limity i komunikaty (frontend)

- Obraz > 20 MiB: odrzucenie z tostem `Image too large (max 20 MB)` **przed** uploadem
  (nie czekamy na błąd serwera). Ten sam komunikat dla plików z dropa.
- Suma `state.attachments + state.uploading + nowe > MAX_FILES`: jak dziś (toast z liczbą).
- Błąd uploadu pojedynczego obrazu: jak dziś (`failed` w `attachFiles`), miniatura znika,
  toast z nazwą i powodem.

## 5. Specyfikacja backendu (minimalna — głównie reuse)

### 5.1 Upload — bez zmian interfejsu, ewentualnie walidacja treści

- `POST /sessions/{id}/uploads` pozostaje bez zmian (multipart `file`, opcjonalnie `path`).
- Nowa walidacja (faza 3, hardening): dla plików o rozszerzeniu/MIME obrazu sprawdzaj
  **magic bytes** (PNG/JPEG/GIF/WebP) zamiast ufać `Content-Type` — odrzuć
  `image/svg+xml` i pliki z niezgodnym nagłówkiem (400, czytelny `detail`).
  Bezpieczeństwo: staged pliki nie są serwowane jako HTML; mimo to SVG nigdy nie trafia
  do `IMAGE_TYPES` (`turn_files.py:24-25`) i nie wolno tego zmieniać.
- Nazwa z klienta jest już sanitizowana (`safe_name`) — screenshoty z generowaną nazwą
  przechodzą bez zmian.

### 5.2 Podgląd staged pliku (przed wysłaniem) — jedyny nowy endpoint

`GET /sessions/{session_id}/uploads/{upload_id}/raw` (lub `?download=1`):

- Zwraca bajty staged pliku z `Content-Type` z `IMAGE_TYPES` (tylko obrazy; inne typy
  → 404/415, żeby nie stać się otwartym proxy plików).
- Autoryzacja: ten sam token co reszta API (`X-App-Token`); brak dodatkowej auth.
- Bezpieczeństwo: ścieżka tylko przez `safe_upload_path` / `upload_root()/session_id`
  (żadnego user-controlled joinu); `upload_id` to uuid-prefix z nazwy pliku — waliduj
  formatem (regex) i istnieniem.
- Cel: miniatury po uploadzie i przed wysłaniem (faza 1 używa `blob:` URL; endpoint
  potrzebny dopiero, gdy miniatura ma przetrwać reload kompozytora — decyzja faza 0).

### 5.3 Turny — bez zmian

- `POST /sessions/{id}/turns` z `attachment_ids` — bez zmian. `deliver_attachments`
  kopiuje obraz do workspace; silnik czyta go narzędziem `Read`. Żadnych zmian w
  `engines/*`, `models.py`, `capabilities.py` w fazach 1–4.

### 5.4 Retencja / sprzątanie

- Usunięcie sesji: już `shutil.rmtree(upload_root()/session_id)` — bez zmian.
- Orphan staged pliki (upload bez wysyłki): brak sprzątania dziś — dodać w fazie 3
  job/cleanup: staged pliki starsze niż 24 h i nieprzypisane do żadnego `Artifact`
  usuwane przy starcie serwera (lub co godzinę). Bez tego staging rośnie w nieskończoność.

## 5.5 Decyzje fazy 0 (zapadłe przy implementacji, 2026-12-26)

- Paste tylko na `#prompt` (nie na całym `.composer-dock` — wklejanie w przyciskach
  nie ma sensu); drag&drop na cały pane czatu z overlayem na docku.
- Schowek z obrazem **i** tekstem: obraz wygrywa (`preventDefault`), tekst pomijany.
- Pusty prompt + załączniki: **dozwolone**; klient i serwer podstawiają
  `Please look at the attached file(s).` (serwer odrzuca pusty prompt bez załączników).
- Miniatury przed wysłaniem: `blob:` URL z `File` (żyją w `state` do wysłania/usunięcia);
  endpoint 5.2 zaimplementowany dla miniaturek **queued turnów po reloadzie**
  (tam nie ma już `File`), gdzie `blob:` nie wystarcza.
- Audyt: `Artifact.meta` zawiera `name`/`subdir`/`size`; po dostawie `copied_to` +
  `path` w katalogu turna. Dodano `meta.is_image` (po rozszerzeniu) — frontend nie musi
  zgadywać. `turn_files` serwuje delivered obrazki przez istniejący `files/raw`.

## 6. Fazy wdrożenia

### Faza 0 — decyzje i audyt (0,5 dnia, bez kodu produkcyjnego)

- Potwierdzić: paste na `#prompt` vs `.composer-dock`; obraz+tekst w schowku (co wygrywa);
  pusty prompt + tylko załącznik (dozwolone + domyślny tekst?); czy `blob:` URL wystarczy
  do fazy 1 (bez endpointu 5.2).
- Zweryfikować: `Artifact` attachmentów w odpowiedzi turna zawiera `meta` z nazwą/
  rozszerzeniem wystarczające do renderu miniaturek w transkrypcie; czy `turn_files`
  serwuje delivered obrazki (root = katalog turna).
- Wyjście: decyzje zapisane w tym pliku (sekcja 3/4), brak niejasności blokujących fazę 1.

### Faza 1 — paste + miniatury przed wysłaniem (główna wartość)

- `chat.js`: handler `paste` na kompozytorze (tylko `image/*`), generowanie nazw
  `screenshot-*.png`, przekazanie do istniejącego `attachFiles`; miniatury `blob:` w
  `#attach-chips`, lightbox z `Download` i ✕; hint `#composer-hint`.
- `style.css`: `.attach-thumb`, overlay lightbox, rozmiary 64×64.
- Kryterium: Ctrl+V screenshot → miniatura → Enter → silnik dostaje plik w workspace.

### Faza 2 — drag & drop + dopracowanie pickera

- `chat.js`: `dragover`/`dragleave`/`drop` + overlay; drop → `attachFiles`; guard
  `caps.ingest`; `preventDefault` na poziomie okna.
- Kryterium: przeciągnięcie 3 plików (w tym 2 PNG) na kompozytor działa jak picker.

### Faza 3 — hardening backendu i sprzątanie

- Magic-bytes walidacja obrazów w `uploads` (5.1), odrzucenie SVG/niezgodnego MIME.
- Endpoint podglądu staged (5.2) — tylko jeśli faza 0 zdecydowała, że `blob:` nie wystarcza.
- Cleanup orphan staged plików (5.4).
- Kryterium: testy backendu (pkt 8) zielone; brak wzrostu `data/uploads/` bez turnów.

### Faza 4 — transkrypcja: miniatury wysłanych obrazów

- `attachChipsForTurn`: miniatury dla `kind="attachment"` z obrazem (źródło: `turn_files`),
  lightbox + `Download`; queued turny renderowane tak samo.
- Kryterium: po reloadzie czatu wysłane screenshoty widać jako miniatury, klik otwiera
  podgląd.

### Faza 5 — opcjonalnie: natywny vision / provider Chats

- Tylko po weryfikacji, który silnik (Claude/Codex) przyjmuje obraz jako natywny input
  i jak to wygląda w `stream-json`/`--json`. Jeśli tak — osobny plan, nie rozszerzanie
  tego dokumentu.
- Provider "Chats" (`provider_chats.py`): ocenić osobno — tam nie ma workspace ani
  `deliver_attachments`, więc to inny mechanizm (base64 w payloadzie modelu).

## 7. Bezpieczeństwo i prywatność

- **Screenshoty mogą zawierać sekrety** (klucze, tokeny, prywatne dane). Toast przy
  pierwszym wklejeniu obrazu: `Screenshots may contain secrets — they are stored as files
  in the workspace.` (jednorazowo per sesja przeglądarki). Bez logowania treści obrazów.
- Brak SVG wszędzie (skrypty); magic bytes, nie MIME z klienta (5.1).
- Path traversal: wyłącznie `safe_name` / `safe_upload_path` / `upload_root()/session_id`;
  `upload_id` walidowany regexem (5.2).
- Limity: 20 MiB / plik, `MAX_FILES` / turn, `MAX_ATTACHMENTS` (500) — bez zmian.
- Pliki delivered do workspace stają się częścią repo/worktree — użytkownik widzi to w
  diffie; brak automatycznego usuwania po turnie (zgodne z zachowaniem dziś).
- Bezpieczeństwo paste: handler nie wywołuje `preventDefault` dla schowków tekstowych;
  nie wklejamy HTML/URL ze schowka jako załączników.

## 8. Testy

### Backend (pytest, istniejące testy uploadów/turnów jako wzór)

- Upload obrazu PNG (magic bytes OK) → 200, `Artifact` po wysyłce turna, plik w workspace
  po `deliver_attachments`.
- Upload „obrazu” z magic bytes tekstu → 400 (faza 3).
- Upload SVG → 400 (faza 3).
- Plik > 20 MiB → 413/400 (jak dziś).
- Endpoint 5.2: obraz → 200 + `image/png`; nieobraz → 404/415; `../` w `upload_id` → 404.

### Frontend (brak testów JS w repo — manualna checklista, faza 1–2)

- Ctrl+V screenshot (Windows `Win+Shift+S`, macOS `Cmd+Shift+4`) → miniatura, upload OK.
- Ctrl+V tekstu → tekst wklejony, brak załącznika.
- Ctrl+V obrazu + tekstu → obraz załączony, tekst pominięty (zgodnie z decyzją fazy 0).
- Wklejenie 3 obrazów naraz → 3 miniatury, kolejka uploadu.
- Obraz > 20 MiB → toast, brak uploadu.
- Drag&drop plików i obrazów → chipy/miniatury; drop poza kompozytorem → brak akcji.
- Usunięcie miniatury przed wysłaniem → brak `attachment_id` w turnie.
- Wysyłka pustego promptu z samą miniaturą → turn queued, plik w workspace.
- Reload strony po wysłaniu → miniatura w transkrypcie (faza 4).
- Agent bez `ingest` → brak hintu, paste/drop ignorowane.

## 9. Kryteria akceptacji (faza 1)

- [x] Ctrl+V / Cmd+V screenshotu w czacie sesji z `ingest` tworzy załącznik z miniaturą.
- [x] Po wysłaniu plik leży w katalogu pracy turna i silnik może go odczytać (`[attachment]` hint).
- [x] Wklejanie tekstu działa bez zmian; picker i katalogi działają bez zmian.
- [x] Brak zmian w `engines/*`, `models.py`, interfejsie `POST /turns`
      (doprecyzowanie: `TurnIn.prompt` może być pusty tylko z załącznikami —
      serwer podstawia domyślny tekst; kształt odpowiedzi bez zmian).
- [x] Limity 20 MiB i `MAX_FILES` egzekwowane też dla paste/drop.

## 10. Pytania otwarte

1. ~~Pusty prompt + tylko załączniki — dozwolone z domyślnym tekstem, czy wymagać tekstu?~~
   **Rozstrzygnięte (faza 0): dozwolone, domyślny tekst serwerowy.**
2. ~~Schowek z obrazem **i** tekstem — obraz wygrywa (rekomendacja) czy wklejać też tekst?~~
   **Rozstrzygnięte (faza 0): obraz wygrywa.**
3. ~~Czy miniatury przed wysłaniem muszą przetrwać reload kompozytora (endpoint 5.2) czy
   wystarczy `blob:` URL na czas edycji turna?~~
   **Rozstrzygnięte (faza 0): `blob:` w kompozytorze; endpoint 5.2 dla queued turnów po reloadzie.**
4. Provider "Chats" (bez workspace) — osobny plan z base64 w payloadzie, czy odrzucić?
   **Nierozstrzygnięte — faza 5, poza tą implementacją.**
5. Czy delivered screenshoty mają znikać z workspace po zakończeniu turna (diff czystszy),
   czy zostać jak inne załączniki?
   **Nierozstrzygnięte — zachowano obecne zachowanie (zostają, jak inne załączniki).**
