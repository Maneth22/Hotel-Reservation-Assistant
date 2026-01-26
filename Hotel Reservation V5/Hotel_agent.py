from langchain.tools import tool
from langchain.agents import create_agent
from langchain_ollama import ChatOllama
import json
import ast
import re
import uuid
from datetime import datetime, date, timedelta
from flask import Flask, request, jsonify, render_template, session
# from flask_sqlalchemy import SQLAlchemy
from functools import lru_cache
from collections import Counter
from pathlib import Path
import requests
from rapidfuzz import process, fuzz
from dateparser import parse as dateparse

app = Flask(__name__)

# ============================================================================
# CONSTANTS & CONFIGURATION
# ============================================================================

API_CONFIG = {
    "base_url": "http://192.168.3.140:8078",
    "auth": {
        "android": {"username": "android", "password": "@ndr0!D@12E45#"},
        "aiexternal": {"username": "AIexternalAPI", "password": "a1e@x$&n!l&12E"}
    },
    "property_id": 1,
    "property_code": "ABR"
}

DATE_SERVICE_URL = "http://localhost:8000/parse"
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


# ============================================================================
# UTILITY FUNCTIONS
# ============================================================================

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
                elif values.get('grain') == 'day':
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
            r'(?:my name is|name is|name:|this is)\s+'
            r'([A-ZÁ-ÖØ-öø-ÿ][\w\-\']+(?:\s+[A-ZÁ-ÖØ-öø-ÿ][\w\-\']+)*)',
            re.I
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
        name_match = name_phrase_pattern.search(text)
        if name_match:
            name = name_match.group(1).strip().title()
        else:
            fallback_pattern = re.compile(
                r'\b([A-ZÁ-ÖØ-öø-ÿ][\w\-\']+(?:\s+[A-ZÁ-ÖØ-öø-ÿ][\w\-\']+)+)\b'
            )
            candidates = fallback_pattern.findall(text)
            excluded = {"full board", "half board", "room only", "all inclusive"}
            candidates = [c for c in candidates if c.lower() not in excluded]
            name = max(candidates, key=len).title() if candidates else None
        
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
        self.no_of_rooms = 1
        self.no_of_guests = 1
        self.rooms = []
        self.user_confirmation = False
        self.reservation_status = False
        self.change_state = False
        self.reservation_id = None
        self.confirmation_url = None
        self.room_rate = 0
    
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
    
    def validate_dates(self):
        """Validate check-in and check-out dates."""
        if not self.check_in:
            return {'state': False, 'value': 'Please provide check-in date'}
        if not self.check_out:
            return {'state': False, 'value': f'For check-in ({self.check_in}), provide check-out date'}
        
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
                    if dimension in ["number", "duration"]:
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
        
        return self.validate_dates()
    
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
                return {'state': False, 'value': f'Confirm Room Category {len(self.room_category)}: {extracted_value}'}
            
            return {'state': False, 'value': f'Choose Room Category {len(self.room_category)+1}: {list(available_rooms.keys())}'}
        
        # Process room types
        if len(self.room_type) != room_count:
            for category in self.room_category:
                room_types = HotelDataService.get_room_types(list(category.values())[0])
                extractor = PhraseExtractor(list(room_types.keys()), threshold=75)
                extracted_value = extractor.extract_with_score(text)[0]
                
                if extracted_value in room_types:
                    self.room_type.append({extracted_value: room_types[extracted_value]})
                    return {'state': False, 'value': f'Confirm bedding type: {extracted_value}'}
                
                return {'state': False, 'value': f'Choose bedding type: {list(room_types.keys())}'}
        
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
                    return {'state': False, 'value': f'Confirm meal plan: {extracted_value}'}
                
                return {'state': False, 'value': f'Choose meal plan: {meal_names}'}
        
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
                self.guest_name = contact_info['name']
            else:
                return {'state': False, 'value': 'Please provide guest name (First Last)'}
        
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
                except Exception:
                    pass
                
                if not self.phone:
                    return {'state': False, 'value': 'Please provide phone number'}
        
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
                    return {'state': False, 'value': 'Please provide email'}
        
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
            return {'state': False, 'value': 'Error calculating room rates'}
        
        self.room_rate = total_sum
        print(f'Total room rate: {total_sum}. Please confirm.')
        return {'state': True, 'value': f'Total room rate: {total_sum}. Please confirm.'}
    
    def create_reservation(self):
        """Create the reservation via API."""
        body = {
            "CountryCode": "LKR",
            "Arrival": str(self.check_in),
            "Departure": str(self.check_out),
            "Rooms": self.rooms,
            "Uuid": self.session,
            "PropertyCode": API_CONFIG['property_code'],
            "Remarks": "Reservation created by AI reservation bot",
            "NoOfAdults": self.no_of_guests,
            "NoOfKids": 0
        }
        
        response = APIService.create_reservation(json.dumps(body, sort_keys=True))
        
        if response.get('HttpCode') == '200':
            data = response.get('Data', {})
            self.reservation_id = data.get('ReservationNo')
            self.confirmation_url = data.get('ConfirmationUrl')
            return {'state': True, 'value': f'Reservation created: {self.reservation_id}', 'url': self.confirmation_url}
        
        return {'state': False, 'value': 'Error creating reservation'}


# ============================================================================
# SESSION MANAGEMENT
# ============================================================================

class SessionManager:
    """Manage user sessions and conversation history."""
    
    def __init__(self):
        self.sessions = {}
        self.history = {}
    
    def get_session(self, session_id):
        """Get or create a session."""
        if session_id not in self.sessions:
            self.sessions[session_id] = ReservationDetails(session_id)
        return self.sessions[session_id]
    
    def add_to_history(self, session_id, role, content):
        """Add message to conversation history."""
        if session_id not in self.history:
            self.history[session_id] = []
        self.history[session_id].append({'role': role, 'content': content})
    
    def get_history(self, session_id, max_messages=10):
        """Get conversation history."""
        history = self.history.get(session_id, [])
        return history[-max_messages:] if max_messages else history

# ============================================================================
# LLM INTEGRATION
# ============================================================================

class LLMService:
    """Handle LLM interactions for natural language responses."""
    
    def __init__(self):
        self.llm = ChatOllama(
            model="qwen3:1.7b",
            temperature=0.2,
            top_p=0.9,
            top_k=40,
            presence_penalty=0.0,
            max_tokens=800,
            repeat_penalty=1.2,
            seed=42
        )
    
    def generate_response(self, messages):
        """Generate response using LLM."""
        response = self.llm.invoke(messages)
        final_response, _ = parse_llm_response(response.content)
        return final_response

# ============================================================================
# MAIN RESERVATION SYSTEM
# ============================================================================

class ReservationSystem:
    """Main reservation system orchestrating all components."""
    
    def __init__(self):
        self.session_manager = SessionManager()
        self.llm_service = LLMService()
    
    def handle_message(self, session_id, user_message):
        """Process user message and return appropriate response."""
        session = self.session_manager.get_session(session_id)
        
        # Check for change requests
        change_state = ReservationUpdateHandler.should_update_reservation(user_message)
        if change_state.get('state') or session.change_state:
            return self._handle_change_request(session, change_state, user_message)
        
        # Process reservation steps
        if not session.check_in or not session.check_out:
            result = session.update_dates(user_message)
            if not result.get('state'):
                return result.get('value')
        
        if not session.rooms:
            result = session.process_room_selection(user_message)
            if not result.get('state'):
                return result.get('value')
        
        if not all([session.guest_name, session.phone, session.email]):
            result = session.extract_contact_info(user_message)
            if not result.get('state'):
                return result.get('value')
        
        if session.room_rate == 0:
            result = session.calculate_room_rates()
            if not result.get('state'):
                return result.get('value')
        
        if not session.user_confirmation:
            confirm_phrases = ["confirm", "yes", "yh", "yeah", "go ahead", "accept"]
            extractor = PhraseExtractor(confirm_phrases, threshold=80)
            if extractor.extract(user_message):
                session.user_confirmation = True
                return "Please review reservation details and confirm."
            return "Please confirm the reservation details."
        
        # Create reservation
        result = session.create_reservation()
        return result.get('value')
    
    def _handle_change_request(self, session, change_state, user_message):
        """Handle reservation change requests."""
        change_key = change_state.get('value')
        session.change_state = True
        
        change_handlers = {
            'check_in': lambda: setattr(session, 'check_in', None),
            'check_out': lambda: setattr(session, 'check_out', None),
            'room_category': lambda: setattr(session, 'room_category', []),
            'room_type': lambda: setattr(session, 'room_type', []),
            'meal_plan': lambda: setattr(session, 'meal_plan', []),
            'guest_name': lambda: setattr(session, 'guest_name', None),
            'phone': lambda: setattr(session, 'phone', None),
            'email': lambda: setattr(session, 'email', None),
        }
        
        if change_key in change_handlers:
            change_handlers[change_key]()
            session.change_state = False
            return f"What would you like to change about your {change_key}?"
        
        session.change_state = False
        return "What would you like to change in your reservation?"
    @tool
    def set_reservation(query: str) -> str:
        """Retrieve User Information for the reservation"""
        return f"Results for: {query}"

    @tool
    def get_reservation_information(location: str) -> str:
        """Get weather information for a location."""
        return f"Weather in {location}: Sunny, 72°F"
    

    def generate_llm_response(self, session_id, user_message, system_instruction):
        """Generate natural language response using LLM."""
        
        system_prompt = f"""You are here to restructure given questions.
        
        Your task: Transform the system instruction into a polite, natural question for the user in the domain of hotel assistance.
        
        System Instruction: {system_instruction}
        
        Rules:
        - Only use information from system_instruction or confirmed conversation details
        - Be polite and maintain hotel-assistant tone
        - Keep responses concise and helpful
        """
        
        messages = [
            {'role': 'system', 'content': system_prompt},
            # {'role': 'user', 'content': user_message}
        ]
        agent = create_agent(self.llm_service, tools=[self.set_reservation, self.get_reservation_information])

        
        # Add conversation history
        history = self.session_manager.get_history(session_id, max_messages=5)
        messages = history + messages
        
        response = self.llm_service.generate_response(messages)
        
        # Update history
        self.session_manager.add_to_history(session_id, 'user', user_message)
        self.session_manager.add_to_history(session_id, 'assistant', response)
        
        return response

class innitiate_agent():
    def __init__(self):
        self.session_manager = SessionManager()
        self.llm_service = LLMService()
        
    
    
    
        
@app.route('/')
def index():
    return render_template('chat.html')

@app.route('/api/init', methods=['GET'])
def init_session():
    session_id = str(uuid.uuid4())
    session[session_id] = {
        'context': {'assistant_guideline':'','check_in': None, 'check_out': None, 'room_category': None, 'room_type': None, 'guests': 1, 'meal_plan': None, 'guest_name': None, 'email': None, 'phone': None, 'room_rate':None,'confirmation':False,'reservation_id':None},
        'history': []
    }
    return jsonify({'session_id': session_id})


@app.route('/api/chat', methods=['POST'])
def chat_handler():
    try:
        system = ReservationSystem()
        data = request.json
        user_message = data.get('message', '')
        print(user_message)
        session_id = data.get('session_id', '')
        print(session_id)
        if not session_id or session_id not in session:
            return jsonify({'error': 'Invalid session ID'}), 400
        agent_response =  system.generate_llm_response(
            session_id,
            user_message,
            response
        )
        
        print(session_response)
    except Exception as e:
        print(str(e))
        session_response = str(e)
        
    return jsonify({
        'response': None,
        'context': session[session_id]['context'],
        'complete': False
    })