# Hotel Reservation Assistant — V5 & V6 Documentation

> **Hotel:** The Palms, Beruwala, Sri Lanka  
> **Tech Stack:** Python 3, Flask, LangChain, Ollama (Qwen 3), FAISS, spaCy, Redis, RapidFuzz  
> **Repository:** Hotel-Reservation-Assistant

---

## 1. Version Comparison

### 1.1 Code Identity

After byte-by-byte comparison of every source file, **V5 and V6 are identical**. All 7 text-based files match exactly:

| File | V5 | V6 | Status |
|------|----|----|--------|
| `app.py` | 1500+ lines | 1500+ lines | Identical |
| `Hotel_agent.py` | 1084 lines | 1084 lines | Identical |
| `Reservation.py` | 1340+ lines | 1340+ lines | Identical |
| `Reservation_modified.py` | 1051 lines | 1051 lines | Identical |
| `data.json` | 7 lines | 7 lines | Identical |
| `hotel_descriptions.json` | 107 lines | 107 lines | Identical |
| `templates/chat.html` | 598 lines | 598 lines | Identical |

The only difference is the directory name: `"Hotel Reservation V5"` vs `"Hotel Reservation V6"`. The FAISS binary files (`.index`, `.pkl`) may differ timestamps but serve the same embedding model.

### 1.2 Directory Layout (both versions)

```
Hotel Reservation V5/  (or V6)
  app.py
  Hotel_agent.py
  Reservation.py
  Reservation_modified.py
  data.json
  hotel_descriptions.json
  templates/
    chat.html
  the_palms_faiss.index
  the_palms_faiss_metadata.pkl
  the_palms_faiss_texts.pkl
```

---

## 2. System Architecture

### 2.1 High-Level Diagram

```
                                         +-------------------+
                                         |   Ollama Server   |
                                         |  localhost:11434  |
                                         |  (qwen3:1.7b)     |
                                         +--------+----------+
                                                  |
                                                  v
+--------+     HTTP      +-------------------+  LLM response  +-------------------+
| Client | <----------> |   Flask App        | <------------ | LangChain Agent    |
| (chat  |              |   (:5000)          |               | (Hotel_agent.py)   |
|  .html)|              |                    |               +-------------------+
+--------+              +--------+-----------+
                                  |
                    +-------------+-------------+
                    |             |              |
                    v             v              v
           +----------+   +----------+   +--------------+
           |  Intent  |   |  FAISS   |   |  Reservation  |
           | Detection|   |  Search  |   |  State Machine|
           +----------+   +----------+   +------+-------+
                                                 |
                    +----------------------------+----------------------------+
                    |                            |                            |
                    v                            v                            v
           +------------------+       +------------------+       +----------------------+
           | Date Parse Serv. |       |  PMS API         |       |  Redis (Sessions)    |
           | localhost:8000   |       |  192.168.3.140   |       |  localhost:6379      |
           +------------------+       +------------------+       +----------------------+
```

### 2.2 Entry Points

| Module | Routes | Purpose |
|--------|--------|---------|
| `app.py` | `GET /`, `GET /api/init`, `POST /api/chat` | Main Flask web application — integrates everything |
| `Hotel_agent.py` | `GET /`, `GET /api/init`, `POST /api/chat` | Alternate Flask app — uses LangChain `create_agent` |
| `Reservation_modified.py` | CLI only (`main()`) | Standalone console reservation system |
| `Reservation.py` | Library (no main) | Core logic module (earlier version) |

---

## 3. Core Classes & Responsibilities

### 3.1 `ReservationDetails`
*Defined in all four `.py` files*

Manages per-session booking state:

```python
check_in / check_out      # Date strings (YYYY-MM-DD)
room_category / room_type / meal_plan  # Lists of {name: id} dicts
guest_name / phone / email # Contact info
no_of_rooms / no_of_guests # Counts
rooms                     # List of room objects for API
user_confirmation         # Boolean flag
reservation_status        # Boolean flag
change_state              # Boolean — in the middle of a change
reservation_id / confirmation_url / room_rate  # Results
ai_message                # (app.py only) Current AI message
```

Key methods:
- `update_dates(text)` — extract & validate dates
- `process_room_selection(text)` — iterative room/meal selection
- `extract_contact_info(text)` — name, email, phone extraction
- `calculate_room_rates()` — total pricing
- `create_reservation()` — final API call

### 3.2 `ReservationUpdateHandler`
*Static utility*

Maps natural-language change keywords to field names:

| User says | Field |
|-----------|-------|
| "change check-in" | `check_in` |
| "change meal" | `meal_plan` |
| "change bed type" | `room_type` |
| "change phone" | `phone` |
| "change email" | `email` |

### 3.3 `DateExtractor`
Calls `http://localhost:8000/parse` for NLP date parsing:

- Intervals: "March 10 to March 13" → (2026-03-10, 2026-03-12) *(checkout-1 day)*
- Single dates: "March 10" → updates whichever field is missing
- Duration: "for 3 nights" → computes checkout from check-in

### 3.4 `ContactInfoExtractor`
Regex-based extraction with Sri Lanka phone handling:

- **Name:** Prefers "my name is X" / "name is X" / "name: X" patterns; falls back to capitalized word pairs
- **Phone:** Recognises `+94XXXXXXXXX`, `07XXXXXXXX`, `94XXXXXXXXXX` formats
- **Email:** Full RFC-like regex with TLD validation

### 3.5 `PhraseExtractor`
Fuzzy matching via `rapidfuzz` (WRatio scorer, `threshold=75`):

- Direct phrase comparison
- n-gram sliding window matching
- `extract_all()` returns distinct matches
- `extract_with_score()` returns best match + score

### 3.6 `HotelDataService`
*`Reservation_modified.py` only*

Static methods wrapping PMS API:
- `get_room_categories()` → list of names
- `get_room_types(cat_id)` → dict of {name: id}
- `get_meal_plans(cat_id)` → list of {Name, Id}
- `check_availability(check_in, check_out)` → dict of {room_name: category_id}

### 3.7 `APIService`
Singleton with `@lru_cache` for HTTP calls:

- Two OAuth2 profiles: `android` (data queries) and `AIexternalAPI` (rates + booking)
- Endpoints: `/token`, `/api/external/roomcategories`, `/api/external/roomtypes`, `/api/external/mealplans`, `/api/external/selectroomavailabilitysummary`, `/api/external/roomratecalculationforai`, `/api/external/createreservationforai`
- Cached for 32 calls per endpoint

### 3.8 `LLMService`
Wraps Ollama `qwen3:1.7b`:

```
temperature=0.2
top_p=0.9
top_k=40
repeat_penalty=1.2
max_tokens=800
```

Parses `<think>...</think>` tags from response.

### 3.9 `SessionManager`

| Version | Storage | TTL | Features |
|---------|---------|-----|----------|
| `app.py` | Redis (`redis://localhost:6379/0`) | 30 min | Pickled objects, capped history (10), auto-eviction |
| `Hotel_agent.py`/`*_modified.py` | In-memory `dict` | None | Simple key-value store |

---

## 4. Reservation State Machine

```
User Input
    |
    v
[Change request?] ----------------------------> Clear field, ask for new value
    | No
    v
[Check-in & Check-out set?] --No--> DateExtractor.extract_dates()
    | Yes
    v
[Rooms selected?] --No--> HotelDataService.check_availability()
    |                       PhraseExtractor.match(room_category)
    |                       PhraseExtractor.match(room_type)
    |                       PhraseExtractor.match(meal_plan)
    | Yes
    v
[Contact info complete?] --No--> ContactInfoExtractor.extract()
    |                             validate_phone()
    | Yes
    v
[Room rate calculated?] --No--> APIService.get_room_rates()
    | Yes
    v
[User confirmed?] --No--> PhraseExtractor.match(confirm_phrases)
    | Yes
    v
APIService.create_reservation()
    |
    v
Reservation ID + Confirmation URL
```

### Room Suggestion Algorithm (`suggest_rooms`)

Greedy largest-capacity-first with brute-force optimisation (3 iterations each for quad/triple/double):

```python
Guest count: 5
Quadraple(4) + Single(1) = 2 rooms   # chosen
Triple(3) + Double(2)    = 2 rooms   # rejected (same count, larger total)
```

---

## 5. Intent Detection (`app.py`)

Regex-based FAQ engine for non-booking queries:

| Intent | Sample Triggers | Response Source |
|--------|----------------|-----------------|
| `hotel_overview` | "tell me about the hotel" | `hotel_descriptions.json` |
| `room_index` | "what rooms do you have" | `hotel_descriptions.json` |
| `room_description` | "describe deluxe room" | `hotel_descriptions.json` |
| `room_facilities` | "what facilities in suite" | `hotel_descriptions.json` |
| `accommodation_policy` | "check-in time" | `hotel_descriptions.json` |
| `children_policy` | "children policy" | `hotel_descriptions.json` |
| `cancellation_policy` | "cancellation" | `hotel_descriptions.json` |

Additionally, spaCy NER pipeline and HuggingFace NER pipeline are loaded for fallback name/person extraction.

---

## 6. External API Reference

### 6.1 PMS API `http://192.168.3.140:8078`

| Endpoint | Auth | Method | Purpose |
|----------|------|--------|---------|
| `/token` | password grant | POST | Get Bearer token |
| `/api/external/roomcategories` | android | POST | List room categories |
| `/api/external/roomtypes` | android | POST | List room types by category |
| `/api/external/mealplans` | android | POST | List meal plans |
| `/api/external/selectroomavailabilitysummary` | android | POST | Availability check |
| `/api/external/roomratecalculationforai` | AIexternalAPI | POST | Calculate rates |
| `/api/external/createreservationforai` | AIexternalAPI | POST | Create booking |

**Credentials:**
- Android: `android` / `@ndr0!D@12E45#`
- AI External: `AIexternalAPI` / `a1e@x$&n!l&12E`

### 6.2 Date Parse Service `http://localhost:8000/parse`

NLP date parser accepting `text`, `locale`, `tz` parameters.

### 6.3 Ollama `http://localhost:11434`

Model: `qwen3:1.7b`

---

## 7. Phone Validation

Flexible validator (`validate_phone`):

| Parameter | Default | Description |
|-----------|---------|-------------|
| `require_country_code` | `False` | Must start with `+` |
| `allow_symbols` | `True` | Allow spaces, dashes, parentheses |
| `min_digits` | 7 | Minimum digit count |
| `max_digits` | 15 | Maximum digit count |
| `allowed_country_codes` | None | Restrict to specific codes |

Sri Lanka handling in extractors:
- `07XXXXXXXX` → stored as-is
- `7XXXXXXXX` (9 digits) → `+94XXXXXXXXX`
- `94XXXXXXXXXX` (11 digits) → `+94XXXXXXXXX`

---

## 8. FAISS Integration

The embedding index (`the_palms_faiss.index`) with accompanying metadata/text pickle files is loaded in `app.py` for semantic search over hotel descriptions.

**Components:**
- `SentenceTransformer` model (not specified, loaded via path)
- `faiss.Index` for vector similarity
- Metadata/text pickles for result mapping

---

## 9. Data Files

### `hotel_descriptions.json`
11 entries covering:
- `hotel_overview` — Location, atmosphere
- `room_index` — Room types list
- `room_description` — Deluxe Room, Suite, Guide Room details
- `room_facilities` — Per-room-type amenities (13-15 items each)
- `accommodation_policies` — Check-in 14:00, Check-out 12:00, No-show 100%
- `children_policy` — Age bands 0-4.99 (free), 5-11.99 (50%), extra bed LKR 3000
- `cancellation_policy` — Sliding scale: 30-21d (25%), 21-14d (50%), 14-7d (75%), <7d (100%)

### `data.json`
Stub file — `[{check_in: "", check_out: ""}]`

---

## 10. Frontend (`templates/chat.html`)

Single-page chat interface with:
- Purple gradient header
- Message bubbles with timestamps
- Bot/User message alignment
- Typing indicator animation
- Quick-reply buttons (context-aware: dates, rooms, contact)
- Reservation summary card shown alongside bot responses
- Confirmation box with Confirm/Cancel buttons
- URL auto-detection and formatting
- Markdown bold (`**text**`) rendering

---

## 11. Dependencies

```
langchain
langchain_ollama
langchain_core
flask
requests
rapidfuzz
dateparser
spacy (with en_core_web_sm model)
sentence-transformers
faiss
transformers
redis
pydantic
```

---

## 12. Differences Between V5 and V6

**Summary: No code differences exist.**

All source files, data files, and templates are byte-for-byte identical. The two directories represent two snapshots of the same codebase. Possible explanations:

1. **Version labelling only** — V5 and V6 were named sequentially but committed without code changes between them
2. **Infrastructure differences** — Not captured in code (e.g., different Docker images, environment variables, or deployment configs outside the repo)
3. **Binary artifacts** — The FAISS `*.index` and `*.pkl` files may differ as they are regenerated artifacts, though they serve the same model

---

## 13. Setup & Running

### Prerequisites
```bash
pip install langchain langchain-ollama flask requests rapidfuzz dateparser spacy sentence-transformers faiss-cpu transformers redis pydantic
python -m spacy download en_core_web_sm
```

### Services Required
```bash
# Ollama (LLM)
ollama pull qwen3:1.7b
ollama serve

# Redis (session storage for app.py)
redis-server

# Date parser service (on :8000)
# (external service, not included in repo)
```

### Run
```bash
# Option 1: Web app
python app.py

# Option 2: LangChain agent
python Hotel_agent.py

# Option 3: CLI
python Reservation_modified.py
```

---

## 14. Room Data Model

```json
{
  "RoomCategoryId": 1,
  "RateCodeHeaderId": 10,
  "RoomTypeId": 2,
  "MealPlanId": 3,
  "NoOfRooms": 1
}
```

Room type mapping:
| Prefix | Name | Capacity |
|--------|------|----------|
| SGL | Single | 1 |
| DBL | Double | 2 |
| TPL | Triple | 3 |
| QUD | Quadraple | 4 |
| TWN | Twin | 2 |

---

## 15. API Example Flow

```
POST /api/init
→ {"session_id": "abc-123"}

POST /api/chat
{"message": "I want 2 rooms for 3 adults from March 10 to March 13", "session_id": "abc-123"}
→ {"response": "Please confirm check-in: 2026-03-10 to 2026-03-12", "context": {...}, "complete": false}
```

The conversation continues iteratively through the state machine until `complete: true`.
