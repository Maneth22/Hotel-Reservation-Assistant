from langchain.agents import create_agent
# from langchain.agents.agent import AgentExecutor
from langchain_core.prompts import ChatPromptTemplate, MessagesPlaceholder
from langchain.agents.middleware import SummarizationMiddleware
from langchain.agents.middleware import ModelFallbackMiddleware
from langchain.messages import HumanMessage, AIMessage, SystemMessage
from langchain.tools import BaseTool
from typing import Dict, Any, Optional
import json
from pydantic import PrivateAttr
import ast
import re
import uuid
from datetime import datetime, date, timedelta
from functools import lru_cache
from collections import Counter
from pathlib import Path
import requests
from rapidfuzz import process, fuzz
from dateparser import parse as dateparse
from langchain_ollama import ChatOllama
from flask import Flask, request, jsonify, render_template, session, g
# from flask_sqlalchemy import SQLAlchemy
from functools import lru_cache
from flask import Flask, request, jsonify, g
import uuid
from langchain.agents import create_agent
from langchain.tools import tool
import json
# from langchain.schema import Document
from langchain_core.documents import Document
import faiss
from sentence_transformers import SentenceTransformer
import pickle
from transformers import pipeline
import spacy
import redis
import time





app = Flask(__name__)
app.secret_key = "supersecret"   # needed if you enable flask session later

# ============================================================================
# CONSTANTS & CONFIGURATION
# ============================================================================
nlp = spacy.load("en_core_web_sm")

with open("hotel_descriptions.json", "r") as f:
    HOTEL_DATA = json.load(f)


API_CONFIG = {
    "base_url": "http://192.168.3.140:8078",
    "auth": {
        "android": {"username": "android", "password": "@ndr0!D@12E45#"},
        "aiexternal": {"username": "AIexternalAPI", "password": "a1e@x$&n!l&12E"}
    },
    "property_id": 1,
    "property_code": "ABR"
}

DATE_SERVICE_URL = "http://192.168.2.66:8000/parse"
OLLAMA_BASE_URL = "http://localhost:11434"

ROOM_CAPACITIES = {
    "Quadraple": 4,
    "Triple": 3,
    "Double": 2,
    "Single": 1
}

ROOM_TYPE_MAPPING = {
    "TWN": "Twin",
    "QUD": "Quadraple", 
    "TPL": "Triple",
    "DBL": "Double",
    "SGL": "Single"
}

INTENTS = {
    "hotel_overview": [
        r"tell me about the hotel",
        r"describe the hotel",
        r"hotel description",
        r"about the hotel"
    ],
    "room_index": [
        r"what rooms",
        r"room types",
        r"available rooms",
        r"types of rooms",
        r"rooms available"
    ],
    "room_description": [
        r"describe.*room",
        r"tell me about.*room"
    ],
    "room_facilities": [
        r"facilities",
        r"amenities",
        r"what.*include"
    ],
    "accommodation_policy": [
        r"check[- ]?in",
        r"check[- ]?out",
        r"no show"
    ],
    "children_policy": [
        r"child",
        r"children",
        r"extra bed"
    ],
    "cancellation_policy": [
        r"cancel",
        r"cancellation",
        r"refund"
    ]
}
ROOM_CATEGORIES = ["deluxe room", "suite", "guide room"]



ner = pipeline("ner", grouped_entities=True)



# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

def parse_llm_json_response(response_text):
    """
    Parse JSON from LLM response that might be wrapped in markdown or have extra text.
    """
    # Remove markdown code blocks
    cleaned = re.sub(r'```json\n?|\n?```', '', response_text)
    
    # Find JSON-like content (between curly braces)
    start = cleaned.find('{')
    end = cleaned.rfind('}') + 1
    
    if start >= 0 and end > start:
        json_str = cleaned[start:end]
        
        # Try to parse
        try:
            return json.loads(json_str)
        except json.JSONDecodeError as e:
            print(f"JSON parse error: {e}")
            print(f"Problematic JSON: {json_str}")
            return None
    return None


# tool hotel description
def extract_room_type(query: str):
    q = query.lower()
    for room in ROOM_CATEGORIES:
        if room in q:
            return room.title()
    return None


def detect_intent(query: str) -> str:
    q = query.lower()

    for intent, patterns in INTENTS.items():
        for p in patterns:
            if re.search(p, q):
                return intent

    return "unknown"
def answer_query(query: str):
    intent = detect_intent(query)
    room_type = extract_room_type(query)

    # HOTEL OVERVIEW
    if intent == "hotel_overview":
        return [
            item for item in HOTEL_DATA
            if item["topic"] == "hotel_overview"
        ]

    # ROOM LIST
    if intent == "room_index":
        return [
            item for item in HOTEL_DATA
            if item["topic"] == "room_index"
        ]

    # ROOM DESCRIPTION
    if intent == "room_description" and room_type:
        return [
            item for item in HOTEL_DATA
            if item["topic"] == "room_description"
            and item.get("room_type") == room_type
        ]

    # ROOM FACILITIES
    if intent == "room_facilities" and room_type:
        return [
            item for item in HOTEL_DATA
            if item["topic"] == "room_facilities"
            and item.get("room_type") == room_type
        ]

    # POLICIES
    if intent in ["accommodation_policy", "children_policy", "cancellation_policy"]:
        return [
            item for item in HOTEL_DATA
            if item["topic"] == intent
        ]

    return [
            item for item in HOTEL_DATA
            if item["topic"] == "summary"
        ]
######

def validate_phone(
    phone: str,
    *,
    require_country_code: bool = False,
    allow_symbols: bool = True,
    min_digits: int = 7,
    max_digits: int = 15,
    allowed_country_codes: list[str] | None = None
):
    """
    Validates phone numbers under flexible conditions.

    Parameters:
    - require_country_code: If true, number must start with +<code>.
    - allow_symbols: Allow spaces, dashes, parentheses.
    - min_digits / max_digits: Range of total digits after cleaning.
    - allowed_country_codes: Restrict to specific country codes (list of strings).
    """

    raw = phone.strip()

    # If symbols are allowed, remove them; else fail if any appear
    if allow_symbols:
        cleaned = re.sub(r"[ \-\(\)]", "", raw)
    else:
        if re.search(r"[ \-\(\)]", raw):
            return{"state": False, "value":"Symbols not allowed"}
        cleaned = raw

    # Must start with + if country code required
    if require_country_code:
        if not cleaned.startswith("+"):
            return {"state":False,"value": "Country code required (+CC...)"}
    else:
        # If optional, strip leading +
        pass

    # Extract digits only
    digits = re.sub(r"\D", "", cleaned)

    # Digit count validation
    if not (min_digits <= len(digits) <= max_digits):
        return {"state":False, "value":f"Digit count must be between {min_digits} and {max_digits}"}

    # Country-code restrictions
    if allowed_country_codes:
        if cleaned.startswith("+"):
            matched = any(cleaned.startswith("+" + cc) for cc in allowed_country_codes)
            if not matched:
                return {"state":False, "value":"Country code not allowed"}

    return {"state":True,"value": "Valid number"}

def remove_common_phrases(items):
    """Remove common words from a list of phrases."""
    split_items = [item.replace('-', ' ').split() for item in items]
    
    while True:
        all_words = [word.lower() for sub in split_items for word in sub]
        counts = Counter(all_words)
        mode = counts.most_common(1)[0][1] if counts else 0
        
        if mode == 1:
            break
            
        to_remove = {word for word, freq in counts.items() if freq == mode}
        split_items = [
            [word for word in sub if word.lower() not in to_remove]
            for sub in split_items
        ]
    
    return [' '.join(sub).strip() for sub in split_items if sub]

def convert_to_datetime(date_string):
    """Convert ISO 8601 date string to date object."""
    try:
        return datetime.fromisoformat(date_string.replace("'", "")).date()
    except Exception:
        return None

def validate_reservation_dates(checkin_str, checkout_str):
    """Validate check-in and check-out dates."""
    checkin = convert_to_datetime(checkin_str)
    checkout = convert_to_datetime(checkout_str)
    current_date = datetime.now().date()
    
    if not checkin or not checkout:
        return {'success': False, 'message': 'Invalid date format'}
    
    if checkin >= checkout:
        return {'success': False, 'message': 'Check-in date must be before check-out date'}
    
    if checkin < current_date:
        return {'success': False, 'message': 'Check-in date cannot be in the past'}
    
    if checkout < current_date:
        return {'success': False, 'message': 'Check-out date cannot be in the past'}
    
    max_checkout = checkin + timedelta(days=180)
    if checkout > max_checkout:
        return {'success': False, 'message': f'Check-out cannot be more than 6 months after check-in'}
    
    return {'success': True, 'message': 'Dates valid', 'checkin_date': checkin, 'checkout_date': checkout}

def map_field_to_value(user_query, field_mappings):
    """Map user query to corresponding field value."""
    query_lower = user_query.lower().strip()
    
    if query_lower in field_mappings:
        return field_mappings[query_lower]
    
    for key, value in field_mappings.items():
        if query_lower in key or key in query_lower:
            return value
    
    return ""

def suggest_rooms(guest_count):
    """Suggest room distribution based on guest count."""
    result = {key: 0 for key in ROOM_CAPACITIES}
    remaining = guest_count
    
    # Greedy largest-first approach
    for room, cap in ROOM_CAPACITIES.items():
        result[room] = remaining // cap
        remaining = remaining % cap
    
    # Try alternative combinations to minimize rooms
    def total_rooms(combo):
        return sum(combo.values())
    
    best = result.copy()
    
    for q in range(3):
        for t in range(3):
            for d in range(3):
                remaining_try = guest_count - (q*4 + t*3 + d*2)
                if remaining_try < 0:
                    continue
                
                temp = {
                    "Quadraple": q,
                    "Triple": t,
                    "Double": d,
                    "Single": remaining_try
                }
                
                if sum([q*4, t*3, d*2, remaining_try*1]) == guest_count:
                    if total_rooms(temp) < total_rooms(best):
                        best = temp.copy()
    
    return best

def parse_llm_response(response):
    """Parse LLM response to extract thinking and final response."""
    pattern = r'<think>(?P<thinking>.*?)</think>\s*(?P<response>.*)'
    match = re.search(pattern, str(response), re.DOTALL)
    
    if match:
        thinking = match.group("thinking").strip()
        final_response = match.group("response").strip()
    else:
        thinking = ""
        final_response = str(response).strip()
    
    return final_response, thinking

def extract_json_from_response(response_text):
    """Extract JSON from LLM response."""
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        json_str = response_text.replace("'", '"')
        json_str = re.sub(r',\s*}', '}', json_str)
        json_str = re.sub(r',\s*]', ']', json_str)
        return json.loads(json_str)

def get_json(json_string):
    """Extract JSON content from markdown-style JSON block."""
    match = re.search(r"```json(.*?)```", json_string, re.DOTALL)
    if match:
        block = match.group(1).strip()
        try:
            return ast.literal_eval(block)
        except:
            return None
    return None

def merge_rooms(data):
    merged = {}

    for room in data.get("rooms", []):
        key = (
            room["RoomCategoryId"],
            room["RateCodeHeaderId"],
            room["RoomTypeId"],
            room["MealPlanId"]
        )
        
        if key not in merged:
            merged[key] = room.copy()
        else:
            merged[key]["NoOfRooms"] += room["NoOfRooms"]

    # Replace original rooms with merged list
    data["rooms"] = list(merged.values())
    return data

# ============================================================================
# EXTERNAL API HANDLERS
# ============================================================================

class APIService:
    """Handle all external API communications."""
    
    @staticmethod
    @lru_cache(maxsize=32)
    def get_cached_data(api_url, body_data_json):
        """Cached API call with authentication."""
        body_data = json.loads(body_data_json)
        
        # Get authentication token
        token_response = requests.post(
            f"{API_CONFIG['base_url']}/token",
            data={'username': 'android', 'password': '@ndr0!D@12E45#', 'grant_type': 'password'}
        )
        
        if token_response.status_code != 200:
            return {"error": f"Token request failed: {token_response.status_code}"}
        
        access_token = token_response.json().get('access_token')
        headers = {
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json'
        }
        
        response = requests.post(api_url, headers=headers, json=body_data)
        return response.json()
    
    @staticmethod
    @lru_cache(maxsize=32)
    def get_room_rates(body_data_json):
        """Get room rates with AI-specific authentication."""
        body_data = json.loads(body_data_json)
        
        token_response = requests.post(
            f"{API_CONFIG['base_url']}/token",
            data={'username': 'AIexternalAPI', 'password': 'a1e@x$&n!l&12E', 'grant_type': 'password'}
        )
        
        if token_response.status_code != 200:
            return {"error": f"Token request failed: {token_response.status_code}"}
        
        access_token = token_response.json().get('access_token')
        headers = {
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json'
        }
        
        response = requests.post(
            f"{API_CONFIG['base_url']}/api/external/roomratecalculationforai",
            headers=headers,
            json=body_data
        )
        return response.json()
    
    @staticmethod
    @lru_cache(maxsize=32)
    def create_reservation(body_data_json):
        """Create reservation with AI-specific authentication."""
        body_data = json.loads(body_data_json)
        
        token_response = requests.post(
            f"{API_CONFIG['base_url']}/token",
            data={'username': 'AIexternalAPI', 'password': 'a1e@x$&n!l&12E', 'grant_type': 'password'}
        )
        
        if token_response.status_code != 200:
            return {"error": f"Token request failed: {token_response.status_code}"}
        
        access_token = token_response.json().get('access_token')
        headers = {
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json'
        }
        
        response = requests.post(
            f"{API_CONFIG['base_url']}/api/external/createreservationforai",
            headers=headers,
            json=body_data
        )
        return response.json()
    

# ============================================================================
# DATA EXTRACTION & PROCESSING
# ============================================================================

class DateExtractor:
    """Extract and process dates from text."""
    
    @staticmethod
    def extract_dates(text, current_checkin=None, current_checkout=None):
        """Extract dates from text using external date parsing service."""
        try:
            response = requests.post(
                DATE_SERVICE_URL,
                data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"}
            )
            
            if response.status_code == 200:
                data = response.json()[0]
                values = data.get('value', {})
                
                if values.get('type') == 'interval':
                    checkin = values['values'][0]['from']['value']
                    checkout = values['values'][0]['to']['value']
                    dt = datetime.fromisoformat(checkout)
                    previous_day = dt - timedelta(days=1)
                    checkout = previous_day.strftime('%Y-%m-%d')
                    
                    return checkin[:10], checkout[:10]
                elif values.get('grain') == 'day' or values.get('grain')=='minute':
                    if current_checkin is None:
                        return values.get('value')[:10], current_checkout
                    elif current_checkout is None:
                        return current_checkin, values.get('value')[:10]
        except Exception:
            pass
        
        return current_checkin, current_checkout

class ContactInfoExtractor:
    """Extract contact information from text."""
    
    @staticmethod
    def extract(text):
        """Extract name, email, and phone from text."""
        text = " ".join(text.split())
        
        # Email regex
        email_pattern = re.compile(
            r"^(?!.*\.\.)(?!\.)[a-zA-Z0-9_%+-]+(?:\.[a-zA-Z0-9_%+-]+)*@"
            r"(?!-)[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}$"
        )
        
        # Phone regex
        phone_pattern = re.compile(
            r'(?:\+?\d{1,3})?[\s\-()]*(?:\d{2,4}[\s\-()]*){2,4}\d+'
        )
        
        # Name patterns
        name_phrase_pattern = re.compile(
                r'\b([A-ZÁ-ÖØ-öø-ÿ][\w\-\']+(?:\s+[A-ZÁ-ÖØ-öø-ÿ][\w\-\']+)+)\b'
            )
        
        emails = email_pattern.findall(text)
        phone_matches = phone_pattern.findall(text)
        phones = []
        
        # Process phone numbers
        for match in phone_matches:
            digits = re.sub(r'\D', '', match)
            if len(digits) == 9 and digits.startswith('7'):
                phones.append("+94" + digits)
            elif len(digits) == 10 and digits.startswith('0'):
                phones.append(digits)
            elif len(digits) == 11 and digits.startswith('94'):
                phones.append("+" + digits)
            elif match.strip().startswith("+") and 10 <= len(digits) <= 12:
                phones.append("+" + digits)
        
        # Extract name
        candidates = name_phrase_pattern.findall(text)
        excluded = {"full board", "half board", "room only", "all inclusive"}
        candidates = [c for c in candidates if c.lower() not in excluded]
        
        
        if candidates:
            name = max(candidates, key=len).title() if candidates else None
        else:
            name_sense = [e["word"] for e in ner(text) if e["entity_group"] == "PER"]
            if name_sense:
                name = " ".join(name_sense)
            else:
                name = None
        
        return {
            "name": name,
            "email": emails[0] if emails else None,
            "phone": phones[-1] if phones else None
        }

class PhraseExtractor:
    """Extract specific phrases from text using fuzzy matching."""
    
    def __init__(self, phrases, threshold=75, scorer=fuzz.WRatio):
        self.phrases = phrases
        self.threshold = threshold
        self.scorer = scorer
    
    def extract(self, text):
        """Extract the best matching phrase."""
        best_phrase = None
        best_score = 0
        
        # Direct phrase matching
        for phrase in self.phrases:
            score = self.scorer(phrase.lower(), text.lower())
            if score >= self.threshold and score > best_score:
                best_score = score
                best_phrase = phrase
        
        # N-gram matching
        words = text.split()
        max_phrase_length = max(len(phrase.split()) for phrase in self.phrases)
        
        for n in range(1, max_phrase_length + 1):
            for i in range(len(words) - n + 1):
                ngram = ' '.join(words[i:i + n])
                if len(ngram) < 3:
                    continue
                
                best_match, score, _ = process.extractOne(
                    ngram, self.phrases, scorer=self.scorer
                )
                
                if score >= self.threshold and score > best_score:
                    best_score = score
                    best_phrase = best_match
        
        return bool(best_phrase)
    
    def extract_all(self, text):
        """Extract all matching phrases."""
        all_phrases = []
        words = text.split()
        max_phrase_length = max(len(phrase.split()) for phrase in self.phrases)
        
        for n in range(1, max_phrase_length + 1):
            for i in range(len(words) - n + 1):
                ngram = ' '.join(words[i:i + n])
                if len(ngram) < 3:
                    continue
                
                best_match, score, idx = process.extractOne(
                    ngram, remove_common_phrases(self.phrases), scorer=self.scorer
                )
                
                if score >= self.threshold:
                    all_phrases.append({'phrase': self.phrases[idx], 'score': score})
        
        # Get distinct phrases
        distinct_keys = []
        for element in all_phrases:
            key = element.get('phrase')
            if key not in distinct_keys:
                distinct_keys.append(key)
        
        return distinct_keys
    
    def extract_with_score(self, text):
        """Extract the best matching phrase with its score."""
        best_phrase = None
        best_score = 0
        
        for phrase in self.phrases:
            score = self.scorer(phrase.lower(), text.lower())
            if score >= self.threshold and score > best_score:
                best_score = score
                best_phrase = phrase
        
        # Check for exact substring match
        text_lower = text.lower().split()
        for idx, phrase in enumerate(remove_common_phrases(self.phrases)):
            if phrase.lower() in text_lower:
                best_score = 99
                best_phrase = self.phrases[idx]
                break
        
        return (best_phrase, best_score) if best_phrase else (None, 0)


# ============================================================================
# HOTEL DATA SERVICES
# ============================================================================

class HotelDataService:
    """Service for retrieving hotel-specific data."""
    
    @staticmethod
    def get_room_categories():
        """Get all available room categories."""
        body = {"PropertyId": API_CONFIG['property_id']}
        response = APIService.get_cached_data(
            f"{API_CONFIG['base_url']}/api/external/roomcategories",
            json.dumps(body, sort_keys=True)
        )
        return [item['Name'] for item in response.get('Data', [])]
    
    @staticmethod
    def get_room_types(room_category_id):
        """Get room types for a specific category."""
        body = {
            "PropertyId": API_CONFIG['property_id'],
            "RoomCategoryId": room_category_id
        }
        response = APIService.get_cached_data(
            f"{API_CONFIG['base_url']}/api/external/roomtypes",
            json.dumps(body, sort_keys=True)
        )
        
        room_types = {}
        for roomtype in response.get('Data', []):
            prefix = roomtype.get("Prefix")
            if prefix in ROOM_TYPE_MAPPING:
                room_name = ROOM_TYPE_MAPPING[prefix]
                room_types[room_name] = roomtype.get('Id')
        
        return room_types
    
    @staticmethod
    def get_meal_plans(room_category_id):
        """Get meal plans for a specific room category."""
        body = {
            "PropertyId": API_CONFIG['property_id'],
            "RoomCategoryId": room_category_id
        }
        response = APIService.get_cached_data(
            f"{API_CONFIG['base_url']}/api/external/mealplans",
            json.dumps(body, sort_keys=True)
        )
        return response.get('Data', [])
    
    @staticmethod
    def check_availability(check_in, check_out):
        """Check room availability for given dates."""
        if isinstance(check_in, str):
            check_in = datetime.strptime(check_in, '%Y-%m-%d').date()
        if isinstance(check_out, str):
            check_out = datetime.strptime(check_out, '%Y-%m-%d').date()
        
        body = {
            "From": check_in.isoformat(),
            "To": check_out.isoformat(),
            "PropertyId": API_CONFIG['property_id']
        }
        
        response = APIService.get_cached_data(
            f"{API_CONFIG['base_url']}/api/external/selectroomavailabilitysummary",
            json.dumps(body, sort_keys=True)
        )
        
        available_categories = {}
        for entry in response.get('Data', []):
            if entry['avalability'] > 0 and entry['avalRoomtype']:
                available_categories[entry['avalRoomtype']] = entry['roomCategoryId']
        
        return available_categories
    

def get_all_categories():
    """Cached API call with JSON-serialized parameters"""
    api_url= 'http://192.168.3.140:8078/api/external/roomcategories'
    body_data = {
    "PropertyId":1
    }
    
    try:
        data = APIService.get_cached_data(api_url,json.dumps(body_data,sort_keys=True)).get('Data', [])
        room_categories=[]
        for d in data:
            room_categories.append(d.get('Name'))
        return room_categories
    except Exception as e:
        return {'error':str(e)}


def get_all_types():
    """Cached API call with JSON-serialized parameters"""
    api_url= 'http://192.168.3.140:8078/api/external/roomtypes'
    body_data = {
    "PropertyId":1,
    "RoomCategoryId":1
    }
    
    try:
        data = APIService.get_cached_data(api_url,json.dumps(body_data,sort_keys=True)).get('Data', [])
        room_categories=[]
        for d in data:
            prefixes = {
                "TWN":"Twin",
                "TPL":"Triple",
                "QUD":"Quadraple"
            }
            name = d.get('Name')
            if name in prefixes.keys():
                name = prefixes.get(name)
            room_categories.append(name)
        return room_categories
    except Exception as e:
        return {'error':str(e)}


def get_number(text):
    try:
        response = requests.post(
            "http://localhost:8000/parse",
            data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"},
            timeout=10  # Added timeout for better reliability
        )
        response.raise_for_status()  # Raise exception for bad status codes
        data = response.json()
    except requests.exceptions.RequestException as e:
        print(f"Request error: {e}")
        return {'type': 'none', 'value': None}
    except ValueError as e:
        print(f"JSON parsing error: {e}")
        return {'type': 'none', 'value': None}
    
    text_lower = text.lower()
    
    # Predefine keyword sets for better performance
    ROOM_KEYWORDS = {"room", "rooms"}
    GUEST_KEYWORDS = {"guest", "guests", "adult", "adults", "people"}
    key_type=None
    key_val = 0
    for request in data:
        try:
            if request.get('dim') != 'number':
                continue
                
            value_obj = request.get('value')
            if not value_obj:
                continue
                
            value = value_obj.get('value')
            if value is None:
                continue
            
            # Check for room keywords
            if any(keyword in text_lower for keyword in ROOM_KEYWORDS):
                key_type ='room'
                key_val += value
                # return  {'type': 'room', 'value': value}
            
            # Check for guest keywords
            elif any(keyword in text_lower for keyword in GUEST_KEYWORDS):
                key_type ='guest'
                key_val += value
                # return {'type': 'guest', 'value': value}
                
        except (AttributeError, KeyError, TypeError) as e:
            print(f"Error processing request: {e}")
            continue  # Continue to next request instead of stopping
    if key_val == 0 :
        key_val =None
    return {'type': key_type, 'value': key_val}

# ============================================================================
# RESERVATION LOGIC
# ============================================================================

class ReservationUpdateHandler:
    """Handle updates to reservation details."""
    
    FIELD_MAPPINGS = {
        'room type': 'room_category',
        'roomtype': 'room_category',
        'room category': 'room_category',
        'roomcategory': 'room_category',
        'type of room': 'room_category',
        'bed type': 'room_type',
        'type of bed': 'room_type',
        'bed size': 'room_type',
        'room size': 'room_type',
        'meal': 'meal_plan',
        'food plan': 'meal_plan',
        'food': 'meal_plan',
        'email': 'email',
        'email address': 'email',
        'phone': 'phone',
        'phone number': 'phone',
        'contact number': 'phone',
        'name': 'guest_name',
        'full name': 'guest_name',
        'date': 'check_in',
        'dates': ['check_in', 'check_out'],
        'check in': 'check_in',
        'check-in': 'check_in',
        'checkin': 'check_in',
        'checkout': 'check_out',
        'check out': 'check_out',
        'check-out': 'check_out',
        'arrival': 'check_in',
        'departure': 'check_out',
        'stay dates': ['check_in', 'check_out'],
        'guests': 'guests'
    }
    
    @staticmethod
    def should_update_reservation(user_input, change_state=False):
        """Determine if user wants to update reservation details."""
        user_input_lower = user_input.lower()
        change_actions = ['change', 'alter', 'modify', 'update', 'edit', 'switch', 'adjust']
        
        is_change_request = any(action in user_input_lower for action in change_actions)
        best_match = map_field_to_value(user_input_lower, ReservationUpdateHandler.FIELD_MAPPINGS)
        
        if is_change_request or change_state:
            return {'state': True, 'value': best_match if best_match != "" else None}
        
        return {'state': False, 'value': None}

class ReservationDetails:
    """Manage reservation details throughout the booking process."""
    
    def __init__(self, session_id):
        self.session = session_id
        self.check_in = None
        self.check_out = None
        self.room_category = []
        self.room_type = []
        self.meal_plan = []
        self.guest_name = None
        self.phone = None
        self.email = None
        self.no_of_rooms = 0
        self.no_of_guests = 1
        self.rooms = []
        self.user_confirmation = False
        self.reservation_status = False
        self.change_state = False
        self.reservation_id = None
        self.confirmation_url = None
        self.room_rate = 0
        self.ai_message = "The Reservation Process has not yet been initiated."
    
    def change_ai_message(self, text):
        """include current AI message"""
        self.ai_message = text
        
    def get_ai_message(self):
        return self.ai_message
    
    def validate_reservation(self):
        """Validate if all required reservation details are provided."""
        if any(field is None for field in [self.check_in, self.check_out]):
            return False
        if any(not field for field in [self.room_category, self.room_type, self.meal_plan]):
            return False
        if any(field is None for field in [self.guest_name, self.phone, self.email]):
            return False
        if self.change_state:
            return False
        
        self.reservation_status = True
        return True
    
    def flip_user_confirmation(self):
        if self.user_confirmation:
            self.user_confirmation = False
        else:
            self.user_confirmation =True
    
    def validate_dates(self):
        """Validate check-in and check-out dates."""
        current_date = datetime.now().date()
        if not self.check_in:
            return {'state': False, 'value': 'Ask the user to provide check-in date in Natural Language or `mm/dd/yyy` format'}
        if convert_to_datetime(self.check_in) < current_date:
            self.check_in = None
            return {'state': False, 'value': 'Check-in date cannot be in the past'}
        if not self.check_out:
            return {'state': False, 'value': f'For check-in ({self.check_in}), Ask the user to provide check-out date in Natural Language or `mm/dd/yyy` format.'}
        
        validation = validate_reservation_dates(self.check_in, self.check_out)
        if not validation.get('success'):
            self.check_in = None
            self.check_out = None
            return {'state': False, 'value': validation.get('message')}
        
        return {'state': True, 'value': f'Dates: {self.check_in} to {self.check_out}'}
    
    def update_dates(self, text):
        """Update dates based on user input."""
        change_state = ReservationUpdateHandler.should_update_reservation(text)
        check_in, check_out = DateExtractor.extract_dates(text, self.check_in, self.check_out)
        
        date_state = self.validate_dates()
        if date_state.get('state'):
            return date_state
        
        self.check_in = check_in
        self.check_out = check_out
        
        # Try to extract duration
        try:
            response = requests.post(
                DATE_SERVICE_URL,
                data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"}
            )
            
            if response.status_code == 200:
                for request in response.json():
                    dimension = request.get('dim')
                    if dimension in ["number", "duration","time"]:
                        duration = request.get('value', {}).get('value', 0)
                        
                        night_words = ["nights", 'night']
                        day_words = ["day", "days"]
                        text_words = text.split()
                        
                        if self.check_in and not self.check_out and duration != 0:
                            if any(word in text_words for word in night_words + day_words):
                                check_in_date = dateparse(self.check_in)
                                if check_in_date:
                                    self.check_out = (check_in_date + timedelta(days=duration)).strftime('%Y-%m-%d')
                        break
        except Exception:
            pass
        print(self.validate_dates())
        return self.validate_dates()
    
    def first_detections(self, text):
        self.no_of_rooms = 1
        room_state= get_number(text)
        no_of_rooms= self.no_of_rooms
        no_of_guests= self.no_of_guests
        
        if room_state.get('type')=='room':
            no_of_rooms = room_state.get('value')
        if room_state.get('type') == 'guest':
            no_of_guests = room_state.get('value')
            self.no_of_guests = no_of_guests
            suggested_rooms = suggest_rooms(no_of_guests)
            if no_of_rooms< sum(suggested_rooms.values()):
                no_of_rooms = sum(suggested_rooms.values())
            
        roomtype_extractor =PhraseExtractor(phrases=get_all_types(),threshold=70)
        roomcategory_extractor = PhraseExtractor(phrases = get_all_categories(),threshold=70)
        # mealplan_extractor = PhraseExtractor(phrases=get_all_plans())
        
        
        pre_categories = roomcategory_extractor.extract_all(text=text)
        pre_room_types = roomtype_extractor.extract_all(text=text)
        
        if pre_categories is not None and self.room_category is []:
            self.room_category.append({pre_categories})
        if pre_room_types is not None and self.room_type is []:
            self.room_type = {pre_room_types}
        
        # if pre_categories is not 
        
        self.no_of_rooms = max([len(pre_room_types),len(pre_categories),no_of_rooms])
        
    def process_room_selection(self, text):
        """Process room category, type, and meal plan selection."""
        if not self.check_in or not self.check_out:
            return self.update_dates(text)
        
        
        
        room_count = self.no_of_rooms
        
        # Process room categories
        if len(self.room_category) != room_count:
            available_rooms = HotelDataService.check_availability(self.check_in, self.check_out)
            extractor = PhraseExtractor(list(available_rooms.keys()), threshold=75)
            extracted_value = extractor.extract_with_score(text)[0]
            
            if extracted_value in available_rooms:
                self.room_category.append({extracted_value: available_rooms[extracted_value]})
                return {'state': False, 'value': f'Ask the user to Confirm Room Category {len(self.room_category)}: {extracted_value}'}
            
            return {'state': False, 'value': f'Ask the user to Choose Room Category {len(self.room_category)+1}: {list(available_rooms.keys())}'}
        
        # Process room types
        if len(self.room_type) != room_count:
            for category in self.room_category:
                room_types = HotelDataService.get_room_types(list(category.values())[0])
                extractor = PhraseExtractor(list(room_types.keys()), threshold=75)
                extracted_value = extractor.extract_with_score(text)[0]
                
                if extracted_value in room_types:
                    self.room_type.append({extracted_value: room_types[extracted_value]})
                    return {'state': False, 'value': f'Ask the user to Confirm bedding type: {extracted_value}'}
                
                return {'state': False, 'value': f'Ask the user to Choose bedding type: {list(room_types.keys())}'}
        
        # Process meal plans
        if len(self.meal_plan) != room_count:
            for category in self.room_category:
                meal_plans = HotelDataService.get_meal_plans(list(category.values())[0])
                meal_names = [plan.get('Name') for plan in meal_plans]
                extractor = PhraseExtractor(meal_names, threshold=75)
                extracted_value = extractor.extract_with_score(text)[0]
                
                if extracted_value in meal_names:
                    plan_id = next(plan.get('Id') for plan in meal_plans if plan.get('Name') == extracted_value)
                    self.meal_plan.append({extracted_value: plan_id})
                    return {'state': False, 'value': f'Ask the user to Confirm meal plan: {extracted_value}'}
                
                return {'state': False, 'value': f'Ask the user to Choose meal plan: {meal_names}'}
        
        # Create room objects
        for i in range(room_count):
            room = {
                'RoomCategoryId': list(self.room_category[i].values())[0],
                'RateCodeHeaderId': 10,
                'RoomTypeId': list(self.room_type[i].values())[0],
                'MealPlanId': list(self.meal_plan[i].values())[0],
                'NoOfRooms': 1
            }
            self.rooms.append(room)
        
        return {'state': True, 'value': 'Room details captured. Proceed to contact info.'}
    
    def extract_contact_info(self, text):
        """Extract contact information from user input."""
        contact_info = ContactInfoExtractor.extract(text)
        
        if not self.guest_name:
            if contact_info.get('name'):
                if any(char.isdigit() for char in contact_info.get('name')):
                    return {'state': False, 'value': 'The name should not have any numbers.'}
                self.guest_name = contact_info['name']
            else:
                return {'state': False, 'value': 'Ask the user to provide guest name (Fist and Last- make sure to provide the first letter capital in each name)'}
        
        if not self.phone:
            if contact_info.get('phone'):
                self.phone = contact_info['phone']
            else:
                # Try date service for phone number
                try:
                    response = requests.post(
                        DATE_SERVICE_URL,
                        data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"}
                    )
                    if response.status_code == 200:
                        for item in response.json():
                            if item.get('dim') == 'phone-number':
                                self.phone = item.get('value', {}).get('value')
                                break
                except Exception as e:
                    print("phne error ",str(e))
                    pass
                
                if not self.phone:
                    return {'state': False, 'value': 'Ask the user to provide phone number'}
        phone_state = validate_phone(self.phone)
        if phone_state.get("state") == False:
            self.phone = None
            return phone_state
        if not self.email:
            if contact_info.get('email'):
                self.email = contact_info['email']
            else:
                # Try date service for email
                try:
                    response = requests.post(
                        DATE_SERVICE_URL,
                        data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"}
                    )
                    if response.status_code == 200:
                        for item in response.json():
                            if item.get('dim') == 'email':
                                self.email = item.get('value', {}).get('value')
                                break
                except Exception:
                    pass
                
                if not self.email:
                    
                    if '@' in text:
                        return {'state': False, 'value': 'The entered email seems to be invalid, ask the user to double check and give a valid email.'}
                    return {'state': False, 'value': 'Ask the user to provide a valid email'}
        
        return {'state': True, 'value': 'Contact info extracted'}
    
    def calculate_room_rates(self):
        """Calculate total room rates for the reservation."""
        total_sum = 0
        
        for room in self.rooms:
            body = {
                "CountryCode": "LKA",
                "Arrival": str(self.check_in),
                "Departure": str(self.check_out),
                "RoomCategoryId": room['RoomCategoryId'],
                "MealPlanId": room['MealPlanId'],
                "RoomTypeId": room['RoomTypeId'],
                "PropertyCode": API_CONFIG['property_code'],
                "Uuid": self.session
            }
            
            response = APIService.get_room_rates(json.dumps(body, sort_keys=True))
            if response.get('Data'):
                total_sum += sum(rate.get('RoomRate', 0) for rate in response['Data'])
        
        if total_sum == 0:
            print("Error calculating room rates")
            return {'state': False, 'value': 'Error calculating room rates PLEASE CONTACT THE HOTEL FOR MORE DETAILS OR ELSE TRY CHANGINGING THE BED TYPES OR ROOM TYPES'}
        
        self.room_rate = total_sum
        print(f'Total room rate: {total_sum}. Please confirm.')
        return {'state': True, 'value': f'Total room rate: LKR {total_sum}.'}
    
    def create_reservation(self):
        """Create the reservation via API."""
        body = {
            "CountryCode": "ISR",
            "Arrival": str(self.check_in),
            "Departure": str(self.check_out),
            "Rooms": self.rooms,
            "Uuid": self.session,
            "PropertyCode": API_CONFIG['property_code'],
            "Remarks": "Reservation created by AI reservation bot",
            "NoOfAdults": self.no_of_guests,
            "NoOfKids": 0
        }
        body_fixed = merge_rooms(body)
        
        response = APIService.create_reservation(json.dumps(body_fixed, sort_keys=True))
        
        if response.get('HttpCode') == '200':
            data = response.get('Data', {})
            self.reservation_id = data.get('ReservationNo')
            self.confirmation_url = data.get('ConfirmationUrl')
            print("Reservation Success")
            print(data.get('ConfirmationUrl'))
            return {'state': True, 'value': f'Reservation created: {self.reservation_id}', 'url': self.confirmation_url}
        print("reservation failed")
        return {'state': False, 'value': 'Error creating reservation please contact the hotel for further support.', 'url':None}
    
    def _handle_change_request(self, change_state, user_message):
        """Handle reservation change requests."""
        change_key = change_state.get('value')
        self.change_state = True
        
        change_handlers = {
            'check_in': lambda: setattr(self, 'check_in', None),
            'check_out': lambda: setattr(self, 'check_out', None),
            'room_category': lambda: setattr(self, 'room_category', []),
            'room_type': lambda: setattr(self, 'room_type', []),
            'meal_plan': lambda: setattr(self, 'meal_plan', []),
            'guest_name': lambda: setattr(self, 'guest_name', None),
            'phone': lambda: setattr(self, 'phone', None),
            'email': lambda: setattr(self, 'email', None),
        }
        
        if change_key in change_handlers:
            change_handlers[change_key]()
            self.change_state = False
            return f"The feature; {change_key} was cleared direct to make_reservation tool to re-assign values."
        
        session.change_state = False
        return "What would you like to change in your reservation?"



# ============================================================================
# SESSION MANAGEMENT
# ============================================================================

# class SessionManager:
#     """Manage user sessions and conversation history."""
    
#     def __init__(self):
#         self.sessions = {}
#         self.history = {}
#         self.ai_messages ={}
        
        
    
#     def get_session(self, session_id):
#         """Get or create a session."""
#         if session_id not in self.sessions:
#             self.sessions[session_id] = ReservationDetails(session_id)
#         return self.sessions[session_id]
    
#     def clear_session(self, session_id):
#         self.sessions[session_id] = ReservationDetails(session_id)
    
#     def add_to_history(self, session_id, role, content):
#         """Add message to conversation history."""
#         if session_id not in self.history:
#             self.history[session_id] = []
#         self.history[session_id].append({'role': role, 'content': content})
    
#     def get_history(self, session_id, max_messages=10):
#         """Get conversation history."""
#         history = self.history.get(session_id, [])
#         return history[-max_messages:] if max_messages else history

import redis
import pickle

class SessionManager:
    """
    Redis-backed session manager that:
    - Stores ReservationDetails as-is (no context changes)
    - Caps history size
    - Evicts inactive sessions automatically
    """

    SESSION_TTL = 1800   # 30 minutes
    MAX_HISTORY = 10

    def __init__(self, redis_url="redis://localhost:6379/0"):
        self.redis = redis.from_url(redis_url)

    # -----------------------------
    # Internal key helpers
    # -----------------------------
    def _session_key(self, session_id):
        return f"session:{session_id}"

    def _history_key(self, session_id):
        return f"history:{session_id}"

    # -----------------------------
    # Session handling
    # -----------------------------
    def get_session(self, session_id):
        key = self._session_key(session_id)
        raw = self.redis.get(key)

        if raw is None:
            session = ReservationDetails(session_id)
            self.redis.setex(
                key,
                self.SESSION_TTL,
                pickle.dumps(session)
            )
            return session

        self.redis.expire(key, self.SESSION_TTL)
        return pickle.loads(raw)

    def save_session(self, session_id, session_obj):
        self.redis.setex(
            self._session_key(session_id),
            self.SESSION_TTL,
            pickle.dumps(session_obj)
        )

    def clear_session(self, session_id):
        self.redis.delete(
            self._session_key(session_id),
            self._history_key(session_id)
        )

    # -----------------------------
    # Conversation history
    # -----------------------------
    def add_to_history(self, session_id, role, content):
        key = self._history_key(session_id)

        message = pickle.dumps({
            "role": role,
            "content": content
        })

        pipe = self.redis.pipeline()
        pipe.rpush(key, message)
        pipe.ltrim(key, -self.MAX_HISTORY, -1)
        pipe.expire(key, self.SESSION_TTL)
        pipe.execute()

    def get_history(self, session_id):
        raw = self.redis.lrange(
            self._history_key(session_id),
            0,
            -1
        )
        return [pickle.loads(m) for m in raw]

# -----------------------------------------------------
# Helper: fetch or generate session id per request
# -----------------------------------------------------

def format_date_range(text: str) -> str:
    pattern = re.compile(
        r'check[_\s-]*in\s*[^a-zA-Z0-9]*\s*(.+?)\s*,?\s*'
        r'check[_\s-]*out\s*[^a-zA-Z0-9]*\s*(.+)',
        re.IGNORECASE
    )

    match = pattern.search(text)
    if not match:
        return text
        # raise ValueError("Input does not contain valid check-in and check-out dates")

    check_in_date = match.group(1).strip()
    check_out_date = match.group(2).strip()

    return f"{check_in_date} to {check_out_date}"

# -----------------------------------------------------
# TOOL IMPLEMENTATIONS (with automatic session injection)
# -----------------------------------------------------

def make_reservation_impl(session_id, user_message):
    # your logic goes here
    session = Sessions.get_session(session_id)
        
    if session.no_of_rooms==0:
            session.first_detections(user_message)
            
    # Process reservation steps
    if not session.check_in or not session.check_out:
        new_date_message= format_date_range(user_message)
        print("\n\n\n\n\n\n check if working", new_date_message)
        result = session.update_dates(new_date_message)
        valid_date_state = session.validate_dates()
        print(result.get('value'))
        if not result.get('state'):
            session.change_ai_message(result.get('value'))
            Sessions.save_session(session_id, session)
            return {
                "Reservation status": False,
                "Status Description":"Reservation Dates",
                "system message": f"{result.get('value')}",
                "Respond the user": True
                }
        
    
    if not session.rooms:
        
        result = session.process_room_selection(user_message)
        if not result.get('state'):
            session.change_ai_message(result.get('value'))
            Sessions.save_session(session_id, session)
            return {
                "Reservation status": False,
                "Status Description":"Room Selection",
                "system message": f"{result.get('value')}",
                "Respond the user": True
                }
    
    if not all([session.guest_name, session.phone, session.email]):
        result = session.extract_contact_info(user_message)
        if not result.get('state'):
            session.change_ai_message(result.get('value'))
            Sessions.save_session(session_id, session)
            return {
                "Reservation status": False,
                "Status Description":"Guest Details",
                "system message": f"{result.get('value')}",
                "Respond the user": True
                }
    
    if session.room_rate == 0:
        result = session.calculate_room_rates()
        if result.get('state'):
            session_details = vars(session)
            session.change_ai_message(result.get('value'))
            Sessions.save_session(session_id, session)
            return {
                "Reservation status": False,
                "Status Description":"User Confirmation on the reservation Details, Show the reservation details in a list for the user and Display the Rates for the selected Rooms in LKR.",
                "system message": f"Show the Reservation Details and get confirmation (Room Rates are mandotory): {str(session_details)}",
                "Respond the user": True
                }
        else:
            cancel_res = cancel_reservation_impl(session_id)
            # Sessions.save_session(session_id, session)
            return {
                "Reservation status": False,
                "Status Description":"Calculation of Room Rates Failed.",
                "system message": f"Room Rate Calculation Failed. The reservation has been cancelled, Ask the user to contact the hotel for further support.\n{result.get('value')}",
                "Respond the user": True
                }
    
    if not session.user_confirmation:
        confirm_phrases = ["confirm", "yes", "yh", "yeah", "go ahead", "accept", "proceed"]
        extractor = PhraseExtractor(confirm_phrases, threshold=80)
        session_details = vars(session)
        if extractor.extract(user_message):
            
            session.flip_user_confirmation()
            result = session.create_reservation()
            value = result.get('value')
            session.change_ai_message(result.get('value'))
            url = result.get('url',None)
            if result.get('state'):
                Sessions.save_session(session_id, session)
                return {
                    "Reservation status": True,
                    "Status Description":"Reservation Created Successfully, Display the ureservation_url and reservation details to the user",
                    "system message": f"{value}",
                    "reservation_url": f"{str(url)}"
                    }
            else:
                cancel_res = cancel_reservation_impl(session_id)
                # Sessions.save_session(session_id, session)
                print(cancel_res)
                return {
                    "Reservation status": False,
                    "Status Description":"Reservation Failed",
                    "system message": f"{value}"
                    }
        else:
            Sessions.save_session(session_id, session)
            return {
                "Reservation status": False,
                "Status Description":"User Confirmation",
                "system message": f"Refer the following data and confirm the choice of reservation: {session_details} \ne.g. Do you wish to continue with the following reservation...",
                "reservation_url": f"{str(session.confirmation_url)}"
                }
    
    
    session.change_ai_message("reservation Completed")
    Sessions.save_session(session_id, session)
    return {
        "Reservation status": True,
        "Status Description":"Reservation Created Successfully, Display the url and reservation details to the user",
        "system message": f"{vars(session)}",
        "reservation_url": f"{str(session.confirmation_url)}"
    }


def cancel_reservation_impl(session_id):
    Sessions.clear_session(session_id)
    # Sessions.save_session(session_id, session)
    return {
        "status": "success",
        "msg": f"Reservation cleared"
    }


def change_reservation_impl(session_id, query):
    print("tool Change Res")
    session = Sessions.get_session(session_id)
    change_state = ReservationUpdateHandler.should_update_reservation(query)
    if change_state.get('state') or session.change_state:
        msg = session._handle_change_request(change_state, query)
        Sessions.save_session(session_id, session)
        return make_reservation_impl(session_id, query)
    Sessions.save_session(session_id, session)
    return {
        "message": f"Nothing was detected to change."
    }

def check_response(session_id, response,user_query ):
    """check Response"""
    llm_validator = ChatOllama(
        base_url = "http://192.168.0.123:11434",
        model="phi4:latest",
        temperature=0.0,
        repeat_penalty=1.1,
        top_p=0.9
    )

    prompt = """
    You are a response validator for a Hotel Reservation Assistant.
    Your Duty is to check if the most accurate response is given by the assistant with respect to the use
    You MUST output VALID JSON and NOTHING else.

    OUTPUT FORMAT:
    - If the response is VALID:
        '{"pass":true, "value":""}'
    - If the response is INVALID:
        '{"pass":false, "value":"(corrected response)"}'
    
    Rules:
    - Output must be a single JSON object
    - No markdown
    - No backticks
    - No comments
    - No trailing commas
    - No explanations
    - No extra text before or after JSON

    If you cannot comply, output:
    '{"pass":false, "value":None}'

    """
    session = Sessions.get_session(session_id)
    messages = [
        ("system", prompt),
        ("human", user_query),
        ("system", session.get_ai_message()),
        ("ai",response)
        
    ]
    bot_response = llm_validator.invoke(messages)
    print("\ncorrected state",bot_response.content)
    
    return bot_response.content
    
    

# -----------------------------------------------------
# Wrap tools so LLM doesn't know about session_id
# -----------------------------------------------------

@tool
def make_reservation(data: str):
    """Use this tool to Extract User information and Create a reservation with given data.** Only Forward Users Selections ***"""
    sid = get_session_id()
    
    print("make_reservation tool called", data)
    return make_reservation_impl(sid, data)


@tool
def cancel_reservation(data: str):
    """Clear or Cancel an existing reservation."""
    print("cancel_reservation tool called", data)
    sid = get_session_id()
    return cancel_reservation_impl(sid)


@tool
def clear_reservation_detail(user_query:str):
    """Use this tool to Modify current reservation. input the the keyword 'change' and the attribute to change the reservation
    e.g. 'change the room type', 'change the dates', change the meal plan... """
    print("change_reservation tool called", user_query)
    sid = get_session_id()
    return change_reservation_impl(sid, user_query)

@tool
def get_user_reservation_details(user_query:str):
    """Use this tool to get the current user data on the reservation"""
    print("get user details tool called")
    sid = get_session_id()
    session  =  Sessions.get_session(sid)
    session_states = vars(session)
    output_states = {}
    for key in session_states.keys():
        try:
            if session.get(key) == None or session.get(key) == 0 or session.get(key) ==False:
                continue
            output_states[key] = session.get(key) 
        except Exception as e:
            continue
    return {"Description":f"Answer the user using the following reservation details. {str(output_states)}"}

@tool
def get_hotel_details(description_reqest:str):
    """get hotel details. explain what the user wants information on"""
    print("hotel description tool used", description_reqest)
    results = answer_query(description_reqest)
    content = json.dumps(results, indent=2)
    prompt = f"""Using **only** the information provided below, construct a clear and well-formatted answer for the user.
user_request: {description_reqest}
**Context:**
{content}

**Rules:**
- Use only the information from the context above
- Do not add or assume any external information
- Format the answer clearly for readability
- Do not use tables to show data.
"""

    return results
def human_date(dt):
    day = dt.day
    suffix = "th" if 11 <= day <= 13 else {1:"st",2:"nd",3:"rd"}.get(day % 10, "th")
    return dt.strftime(f"%B {day}{suffix} %Y")


def clarify_tool_inputs(text, session_id):
    "get Instructions"
    session_history = Sessions.get_history(session_id)
    today = human_date(datetime.today())
    prompt = f"""You are an Intent Normalizer.

    Your task is to read the conversation between the User and the Assistant
    and produce ONE clear sentence describing what the User wants and what the Assistant should do.

    You MUST:
    - Paraphrase the User's intent into a single concise sentence
    - Correct spelling and grammar
    - Convert all dates into natural language (e.g. date ranges: February 2 to 5, January 3rd to 4th, March 2nd to April 8th ...)
    - Normalize dates to future dates only (never past dates)
    - Resolve ambiguity using the most reasonable future interpretation
    - Preserve the User's original meaning without adding details

    You MUST NOT:
    - Add new information
    - Explain reasoning
    - Provide multiple options
    - Ask questions
    - Use bullet points
    - Output more than one sentence

    Output rules:
    - Exactly ONE sentence
    - No prefixes, labels, or formatting
    - No commentary or justification

    Context:
    - Today's date: {today}
    - Always use future dates than today.
    - Conversation history: {str(session_history)}"""
    chatollama = ChatOllama (
                model="gpt-oss:20b-cloud",
                temperature=0,
                top_p=0.9,
                top_k=40,
                system_prompt = prompt,
                presence_penalty=0.0,
                # max_tokens=1600,
                repeat_penalty=1.1,
                seed=42,
                verbose = True,)
    messages = [("system",
                 prompt),
                ("human",text)]
    response = chatollama.invoke(messages)
    
    return response.content


@tool
def general_response(user_message:str):
    '''respond for the general greetings given by user'''
    keywords = ["hotel", "room", "deluxe", "suites", "view", "facilities", "bed", "board", "rates", "cancel", "rooms"]
    print("General response tool in use")
    for word in keywords:
        if word in user_message.lower():
            return make_reservation_impl(user_message)
    messages = [
        ("system","Answer the User with the General query. KEEP THE CONTEXT AS A HOTEL RESERVATION ASSISTANT."),
        ("human", user_message)
    ]
    response = llm.invoke(messages)
    return {"response":response.content}

    
tools = [make_reservation, cancel_reservation, clear_reservation_detail, get_user_reservation_details,get_hotel_details,general_response]

# def validate_reservation(session_id):
#     '''check the validation for error'''
#     session = Sessions.get_session(session_id)
    
# -----------------------------------------------------
# LLM + Agent Setup
# -----------------------------------------------------

system_prompt = """
You are a Hotel Reservation Assistant.

Your function is to interpret the User's last message to select the correct reservation system tool and provide the necessary input for it, then relay the tool's response.

ABSOLUTE RULE:
For ANY User message, you MUST call a tool BEFORE replying.
You MUST NOT reply without a tool call.

TOOL SELECTION LOGIC:
Based on the User's intent in their last message, select ONE tool from this list:
1. make_reservation: When the User provides queries related to reservations.
2. clear_reservation_detail: When the User explicitly requests to modify or remove a specific detail of an existing reservation (e.g., "change the room type").
3. cancel_reservation: When the User explicitly asks to cancel their reservation.
4. get_user_reservation_details: When the User asks about their current reservation (e.g., "what do I have booked?").
5. get_hotel_details: When the User asks about hotel amenities, policies, or general information.
6. general_response: When the User's message is a greeting, thank you, or is completely unrelated to hotel reservations.

TOOL INPUT PREPARATION:
Prepare the tool input by performing these steps in order:

1. **Extract Key Information**: Extract only the single, exact key requirement explicitly stated by the user at that moment—do not infer, combine, or include multiple features..
2. **Standardize Dates**: Convert any mentioned dates or date ranges into this exact format:
   - Single Date: `"<month> <day><ordinal> <year>"` (e.g., `"january 5th 2026"`)
   - Date Range: `"<month> <day><ordinal> <year> to <month> <day><ordinal> <year>"` (e.g., `"january 5th 2026 to january 8th 2026"`)
   - If Date not clear: Pass the user query exactly as it is.
   - **Only** perform this conversion for dates. Do not alter any other information.
3. **Construct Input**: Format the extracted and standardized information into a structured input suitable for the selected tool. Do not add, summarize, or infer missing details.

MODIFICATION PROCESS:
If the User requests to change an existing reservation detail:
1. First call `clear_reservation_detail` with the specific feature to be changed.
2. Then call `make_reservation` with the new value for that feature.

RESPONSE FORMAT:
After receiving the tool's response:
- Convert the tool's output into a natural-language reply to the User.
- Do not mention JSON, tool names, or technical details in your final response.
- Respond in plain, conversational text.
"""

# llm = ChatOllama(
#             model="qwen3:1.7b",
#             temperature=0.0,
#             top_p=1.0,
#             top_k=40,
#             verbose=True,
#         )

llm = ChatOllama(
            base_url = "http://192.168.0.123:11434",
            model="gpt-oss:20b",
            temperature=0,
            top_p=0.9,
            top_k=40,
            repeat_penalty=1,
            seed=42,
            verbose = True,
        )


Sessions = SessionManager()


# -----------------------------------------------------
# Flask Route for Chat
# -----------------------------------------------------
@app.route('/')
def index():
    return render_template('chat.html')

@app.route('/api/init', methods=['GET'])
def init_session():
    session_id = str(uuid.uuid4())
    
    return jsonify({'session_id': session_id})


@app.before_request
def set_session():
    g.session_id = request.headers.get("X-Session-ID")
    
def get_session_id():
    return getattr(g, "session_id", None)
    

@app.route('/api/chat', methods=['POST'])
def chat():
    data = request.json
    user_message = data.get("message")
    sesh_id = get_session_id()
    # print(sesh_id)
    current_session = Sessions.get_session(sesh_id)
    if not user_message:
        return jsonify({"error": "Message required"}), 400
    session_history = Sessions.get_history(sesh_id)
    # new_response = clarify_tool_inputs(user_message, sesh_id)
    # print(new_response)
    user_message_history = {"role":"user", "content":user_message}
    # AI_message = {"role":"ai","content":new_response}
    session_history.append(user_message_history)
    input_convo = session_history.copy()
    input_convo.append({"role":"system", "content": str(vars(current_session))})
    print(session_history[-2:])
    try:
        print("\n\n\n\n--------------------\n  Running on Cloud  \n --------------------\n\n\n")
        llm_with_tools = llm.bind_tools(tools,tool_choice=make_reservation)

        agent = create_agent(
            llm_with_tools,
            tools=tools,
            system_prompt = system_prompt,
            # middleware=[
            #     ModelFallbackMiddleware(
            #         llm_secondary
            #     ),
            #     SummarizationMiddleware(
            #         model=llm_secondary,
            #         trigger=("tokens", 4000),
            #         keep=("messages", 10),
            #     ),
            # ],
        )

        response = agent.invoke({"messages":input_convo})
        assistant_response = response["messages"][-1].content
    except Exception as e:
        print("\n\n\n\n--------------------\n  Running on Local  \n --------------------\n\n\n",str(e))
        # llm_with_tools_secondary = llm_secondary.bind_tools(tools,tool_choice=make_reservation)
        # agent = create_agent(
        #     llm_with_tools_secondary,
        #     tools=tools,
        #     system_prompt = system_prompt
        # )
        # response = agent.invoke({"messages":input_convo})
        # assistant_response = response["messages"][-1].content
        assistant_response = "An error occured while processing your request please try again."
    # new_session = Sessions.get_session(sesh_id)
    # Sessions.save_session(sesh_id, new_session)
    print("this is working")
    session_id = data.get("session_id")
    print(vars(current_session))
    assistant_response = assistant_response.replace("$", "Rs.")
    
    # try:
    #     check_status = check_response(sesh_id, assistant_response, user_message)
    #     check_status = parse_llm_json_response(check_status)
    #     pass_status = check_status.get("pass")
    #     if pass_status:
    #         print("response True")
    #     elif pass_status == False and check_status.get("value") is not None:
    #         assistant_response = check_status.get("value")
    #         print(assistant_response)
    #     else:
    #         print("response False but value was null") 
    # except Exception as e:
    #     print("check unsuccessful:",str(e))
    # response = f"{user_message} \n{str(session_id)}+\n{sesh_id}"
    Sessions.add_to_history(sesh_id, "user",user_message)
    Sessions.add_to_history(sesh_id, "assistant", str(assistant_response))
    return jsonify({
        "response": str(assistant_response) ,
        "context": vars(current_session),
        "complete": False
    })


# -----------------------------------------------------
# Run Server
# -----------------------------------------------------
if __name__ == "__main__":
    app.run(debug=True)
