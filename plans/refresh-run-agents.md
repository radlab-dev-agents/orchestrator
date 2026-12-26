# Refresh (aktualizacja) agentów w ramach istniejącego runu

Status: **zaimplementowane (fazy 1–4); faza 2 (refresh + rerun w jednym kliknięciu) pozostaje opcjonalna**. Implementacja: 2026-12-26 — backend (serwis + trasy + `stale`), frontend per węzeł i globalny, diagram.

## 1. Problem

Run pada albo użytkownik chce go wznowić / rerunować od wybranego agenta. W międzyczasie zmienił ustawienia tego agenta (prompt, model, narzędzia, `env_set_ids` itd.) i oczekuje, że rerun pójdzie z **nowymi** ustawieniami.

Dziś tak się nie dzieje: rerun zawsze odtwarza stan, w którym run był uruchomiony. Użytkownik musi albo zaakceptować stary snapshot, albo odtworzyć run od zera (nowy `FlowRun` ze świeżym `stamp_run()`), tracąc wyniki kroków powyżej.

## 2. Jak to działa dziś (przyczyna źródłowa)

Run nie trzyma żywych definicji, tylko ich **snapshoty wersji**:

- `FlowRun.agent_versions: {agent_id: version_id}` — `backend/app/models.py:326` (zwykły dict JSON, nie FK — celowo, historia runu ma przetrwać edycje/usunięcia definicji). `FlowRun.flow_version_id` (`backend/app/models.py:322-325`) analogicznie zamraża graf flow.
- `stamp_run()` w `backend/app/services/versions.py:289` przy starcie runu: `ensure_version()` dla flow oraz dla każdego odrębnego `agent_id` spośród węzłów `kind == "agent"` w snapshotowym grafie (dedup po `agent_id`).
- `agent_for_run(db, run, agent)` (`backend/app/services/versions.py:347`) zwraca transientnego agenta zbudowanego z zapisanego `DefinitionVersion.payload` (albo żywego agenta, gdy stempla brak). Silnik woła go w `_run_agent_node()` (`backend/app/flows/engine.py:478`) i przypina wynikowy `agent_version_id` do tworzonego `Turn` (`backend/app/flows/engine.py:576`); runner wykonuje turn z pinowanej wersji (`backend/app/runner.py:599-601`, `versions.agent_execution()`).
- `apply_rerun()` (`backend/app/flows/engine.py:1577`) resetuje `NodeRun`y docelowe (w tym `turn_id = None`, więc nowy turn dostanie świeży pin z `agent_for_run()`), ale **nigdy nie dotyka `FlowRun.agent_versions`**. Stąd rerun zawsze odtwarza stary snapshot agenta.

Wniosek: jedyne miejsce, które trzeba zmienić, to **stempel** `agent_versions` — silnik i runner już czytają go w momencie kolejkowania każdego węzła, więc sama aktualizacja stempla wystarcza, by rerun użył nowej definicji. Nie trzeba zmieniać silnika, kolejkowania ani runnera.

## 3. Decyzje projektowe (rozstrzygnięte)

| # | Decyzja | Uzasadnienie |
|---|---|---|
| D1 | Refresh **re-stempluje** `agent_versions[agent_id]` na bieżącą definicję agenta przez `ensure_version(source="run-refresh", ...)`, a nie usuwa stempel. | Usunięcie stempla sprawiłoby, że run podąża za żywym agentem — edycja po refreshu zmieniałaby zachowanie runu w locie i niszczyła odtwarzalność. Re-stempel zachowuje model pinowania: snapshot, tylko nowszy. |
| D2 | Jednostką refreshu jest **`agent_id`**, nie węzeł. Przycisk przy węźle mapuje się na `definition.agent_id`; ten sam agent na kilku węzłach aktualizuje się raz i dotyczy wszystkich. | `agent_versions` jest kluczowane po `agent_id`; `stamp_run()` już tak dedupuje. |
| D3 | Refresh dozwolony tylko przy runie w stanie **terminalnym** (`succeeded` / `failed` / `cancelled`). Przy `running` / `pending` → `409`. | `agent_for_run()` jest czytane per węzeł w momencie kolejkowania — refresh w trakcie runu zmieniłby tylko jeszcze niekolejkowane węzły, tworząc niespójny run (część kroków na starej, część na nowej wersji). Użytkownik najpierw zatrzymuje run (istniejący `POST /flow-runs/{id}/cancel`, `backend/app/api/routes/flows.py:1227`), potem refreshuje. |
| D4 | Refresh **nie rusza** istniejących `Turn`ów: ich `agent_version_id` pozostaje historyczny. Dotyczy to też turnów już zakolejkowanych (pin ustalony przy kolejkowaniu). | Historia „co faktycznie się wykonało" musi być wierna. Nowy pin dostaje dopiero turn utworzony przy kolejnym rerun (rerun kasuje `turn_id` w `apply_rerun()`). |
| D5 | Refresh **nie rusza** `flow_version_id` ani kształtu grafu. | To osobny, świadomy temat (zmiana grafu = nowy run / rollback flow). Graf pozostaje zamrożony; refresh dotyczy wyłącznie definicji agentów. |
| D6 | Refresh i rerun to **dwa osobne kroki** (refresh → potem ręczny rerun). Bez flagi `refresh_agents` na `FlowRerunIn` w MVP. | Jawność: użytkownik widzi diff i potwierdza zmianę stempla przed ponownym uruchomieniem. Flaga „refresh + rerun w jednym" to kandydat na fazę 2 (sekcja 9). |
| D7 | Idempotentność: refresh agenta, którego stempel już wskazuje najnowszą wersję, zwraca `updated: false` i nie pisze nic. | `ensure_version()` → `record_version()` dedupuje po `payload_hash` (SHA-256 kanonicznego JSON, `backend/app/services/versions.py:160-186`), więc to zachowanie dostajemy za darmo. |
| D8 | Brak migracji bazy. | Zmiana dotyczy wyłącznie wartości w istniejącej kolumnie JSON `flow_runs.agent_versions`; `backend/app/migrate.py` i tak robi tylko `create_all` + brakujące kolumny. |

## 4. UX

### 4.1 Ikona przy węźle (per agent)

- W widoku szczegółów runu (`backend/app/static/js/views/runs.js`, `detail()` od linii 305): obok istniejącego chipu wersji agenta (`data-agent-version`, linia ~431) pojawia się mały przycisk refresh (`icon('refresh')` — ikona już istnieje w `backend/app/static/js/ui.js:11`), widoczny tylko, gdy agent jest **nieaktualny** (`stale`, patrz 5.3) i run jest terminalny. Kliknięcie otwiera modal z diffem (stary snapshot vs bieżąca definicja, semantyczny diff leaf-po-leaf) i przyciskiem „Update agent in this run".
- W diagramie runu (`backend/app/static/js/views/flow-diagram.js`, `mountFlowDiagram()` od linii 840): nowy callback `onRefreshAgent(agent_id, node_key)` i przycisk `.fd-refresh` obok `.fd-rerun` (linie 980-981), tylko dla węzłów `kind === 'agent'` z `agent_id` i tylko gdy agent jest `stale`. Pan/pick muszą ignorować `.fd-refresh` tak jak dziś `.fd-rerun` (linie 1098, 1138). Styl CSS analogiczny do `.fd-rerun` (`backend/app/static/css/style.css:1590-1598`), np. `.fd-node:hover .fd-refresh`.
- Obie powierzchnie wołają ten sam handler w `runs.js` (modal diff → POST refresh → `load()`), więc diagram i lista nie rozjeżdżają się.

### 4.2 Przycisk „Update all agents" (globalny)

- W nagłówku karty runu w `runs.js` (obok chipu `run-flow-version` i przycisku Refresh, linie 355-374), widoczny, gdy istnieje co najmniej jeden `stale` agent i run jest terminalny. Etykieta zawiera licznik, np. `Update all agents (2)`.
- Modal podsumowujący: lista agentów z `stale` (nazwa, `vN → vM`), dla każdego rozwijany diff; agenci już aktualni są pomijani. Potwierdzenie → `POST .../agents/refresh-all` → toast z wynikiem per agent → `load()`.

### 4.3 Badge nieaktualności

- Chip `agent vN` przy węźle dostaje oznaczenie `· changed since` (symetrycznie do chipu flow, `runs.js:355`) i/lub klasę ostrzegawczą, gdy `stale`. Diagram pokazuje kropkę/ikonkę przy węźle agenta `stale` (opcjonalnie — patrz faza 2).

## 5. API

Trasy w `backend/app/api/routes/flows.py` (obok `rerun_flow_run`, linia 1068) lub — jeśli plik urośnie — w nowym module `backend/app/api/routes/run_agents.py` zarejestrowanym w routerze głównym; schematy w `backend/app/api/routes/schemas.py` obok `FlowRerunIn` (linia 551). Wszystkie odpowiedzi przez istniejący `_rows()` / `version_out()`.

### 5.1 `POST /api/flow-runs/{flow_run_id}/agents/{agent_id}/refresh`

- Body: puste (lub brak).
- Błędy: `404` run nie istnieje; `404` agent nie istnieje; `409` agent zarchiwizowany (`is_archived` — `agent_payload()` pomija to pole, więc refresh zarchiwizowanego agenta byłby cichy i mylący); `409` run nie jest terminalny; `409` agent nie występuje w snapshotowym grafie runu (brak w `agent_versions` — nic do refreshowania).
- Sukces `200`: `{ok: true, agent_id, updated: bool, previous_version_id, version: <version_out>}`. Gdy `updated: false` (stempel już najnowszy) — bez zapisu.
- Działanie: `ensure_version(db, "agent", agent, source="run-refresh", label=f"run {run.id[:8]}")`; `run.agent_versions[agent_id] = version.id`; `_log(db, "flow_run.agent_refreshed", "flow_run", run.id, {...})` (`_log` z `backend/app/api/routes/common.py:26`); `bus.publish(f"flow:{flow_run_id}", {"kind": "flow_run.agent_refreshed", "agent_id": ...})`, żeby otwarte widoki runu się przeładowały.

### 5.2 `POST /api/flow-runs/{flow_run_id}/agents/refresh-all`

- Body: puste. Brak nowych schematów wejściowych.
- Przeszukuje wszystkie klucze `agent_versions` (tożsamość z grafem snapshotowym, dedup po `agent_id` już wbudowany), refreshuje każdy `stale` i zwraca raport per agent: `[{agent_id, name, status: "updated" | "current" | "missing" | "archived", previous_version_id, version_id}]`. Jeden zły agent (usunięty/zarchiwizowany) **nie** przerywa pozostałych — w przeciwieństwie do 5.1 zwraca raport, nie wyjątek.
- `409` wyłącznie, gdy run nie jest terminalny (spójnie z D3); `404`, gdy run nie istnieje.
- Jeden wpis audit logu na run (`flow_run.agents_refreshed`) z listą zaktualizowanych `agent_id` + jedno `bus.publish` (nie jedno na agenta).

### 5.3 Stan aktualności — rozszerzenie istniejącego endpointu

`GET /api/flow-runs/{flow_run_id}/definition` (`backend/app/api/routes/versions.py:213`) już zwraca `agents: [{entity_type, entity_id, version, current_version}]` z payloadami i jest już pobierany w `load()` (`runs.js:309-340`). Zamiast nowego endpointu statusu dodać do każdej wpisy `stale: bool` (stemplowana wersja `id` ≠ `latest_version()` `id`; brak stempla lub brak bieżącej wersji → `stale: false`) oraz `current_version_no` (dla etykiet `vN → vM`). Frontend liczy diff z już pobranych payloadów albo reużywa `GET /api/agents/{agent_id}/versions/{version_id}/diff?against=<current_id>` (`backend/app/api/routes/versions.py:153`) w modalu — bez nowych tras diff.

## 6. Serwis (backend)

W `backend/app/services/versions.py`, obok `stamp_run()`:

```python
async def refresh_run_agent(db, run, agent_id) -> RefreshResult  # jeden agent
async def refresh_all_run_agents(db, run) -> list[RefreshResult]  # wszyscy
```

- `refresh_run_agent` realizuje: walidację członkostwa w `agent_versions`, pobranie żywego agenta, `ensure_version(source="run-refresh")`, podmianę klucza w `run.agent_versions` (kopia dict przed zapisem — mutacja JSON w SQLAlchemy wymaga przypisania nowej wartości, nie mutowania w miejscu).
- `refresh_all_run_agents` iteruje po `sorted(run.agent_versions)` i zbiera wyniki; nie rzuca na `missing`/`archived`.
- **Silnik, `apply_rerun()` i runner bez zmian** — po refreshu istniejący rerun naturalnie kolejkuje turny z nowym pinem. To świadome ograniczenie zakresu: cała logika nowej funkcjonalności mieści się w dwóch helperach + dwóch trasach + rozszerzeniu definicji.

## 7. Przypadki brzegowe

- Agent usunięty po starcie runu: stary snapshot wciąż działa (wersje są niezależnymi wierszami), refresh single → `404`, bulk → `status: "missing"`, stempel bez zmian.
- Agent edytowany tylko geometrycznie / bez semantycznej zmiany: `record_version()` zwraca najnowszą wersję (`updated: false`), brak nowego wiersza.
- Ten sam agent na wielu węzłach: jeden wpis w `agent_versions`, jeden refresh, wszystkie węzły widzą nowy chip.
- Refresh po refresh: drugi raz `updated: false` (D7).
- Rerun po refreshu: nowe turny dostają nowy `agent_version_id`; stare turny w historii zachowują stary pin (D4).
- Run child / subflow / foreach: refresh dotyczy tylko runu, którego dotyczy żądanie (jego własnego `agent_versions`); **bez rekurencji** do runów dzieci — użytkownik refreshuje je z ich własnych widoków (linki „sub-flow run →" / „item runs" już istnieją w `runs.js`).
- Run przed wersjonowaniem (pusty `agent_versions`): brak przycisków; single → `409`, bulk zwraca pusty raport. Bez backfillu — to poza zakresem.
- Plan/chain runs: brak — feature dotyczy wyłącznie `FlowRun`.

## 8. Testy

- `backend/tests/test_versions.py` (styl: wywołanie funkcji tras bezpośrednio, np. `test_agent_versions_and_rollback` od linii 62): refresh zmienia tylko stempel; drugi refresh idempotentny; `missing`/`archived`/`non-terminal` → właściwe kody; refresh-all raportuje mieszane wyniki; po refreshu `agent_for_run()` zwraca nową definicję, a stary `Turn` zachowuje stary pin.
- `backend/tests/test_resume.py` / `test_flows.py`: rerun po refreshie kolejkuje turn z nowym `agent_version_id`, a węzły powyżej punktu rerun zostają nietknięte.
- JS: `backend/tests/test_diagram_js.py` (montowanie `.fd-refresh`, guardy pan/pick) i `test_js_imports.py` (brak złamanych importów); ręczny smoke: run `failed` → zmień agenta → refresh per węzeł → rerun from here → turn ma nową wersję; przycisk „Update all" przy dwóch `stale` agentach.
- Kryterium akceptacji: `pytest backend/tests/test_versions.py backend/tests/test_resume.py backend/tests/test_flows.py` zielone; `git status` pokazuje tylko nowe/zmienione pliki z sekcji 9.

## 9. Kolejność wdrożenia (fazy)

1. **Serwis + trasy** (sekcje 5–6): helpery w `versions.py`, dwie trasy, `stale` w definicji. Bez frontendu — testowalne przez API.
2. **Frontend per węzeł**: chip/badge + ikona w `runs.js`, handler z modalem diff, `load()` po sukcesie.
3. **Frontend globalny**: przycisk „Update all agents" + modal zbiorczy.
4. **Diagram**: `onRefreshAgent` + `.fd-refresh` (opcjonalne, po 2–3; diagram jest drugorzędną powierzchnią).
5. **Faza 2 (opcjonalnie, poza MVP)**: flaga `refresh_agents` / `refresh_scope: "downstream"` na `FlowRerunIn` — refresh tylko agentów węzłów docelowych rerun (`downstream_of(graph, node_key)`, jak w `apply_rerun()`) w ramach jednego kliknięcia; badge `stale` w diagramie; refresh przy `running` z wymuszonym zatrzymaniem (spójne z `apply_rerun()`).

## 10. Poza zakresem (jawnie)

- Refresh definicji flow (`flow_version_id`) i kształtu grafu.
- Node-level overrides (np. przypięty `effort`, prompt węzła) — one żyją w grafie, nie w agencie.
- Inputs / context runu, merge worktree, plan/chain runs.
- Usuwanie / wycofywanie starych wersji po refreshie — wersje są trzymane w całości, refresh tylko przesuwa wskazanie.
