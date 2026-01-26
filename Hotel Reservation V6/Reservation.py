import json
import ast
import requests
from difflib import get_close_matches, SequenceMatcher
from datetime import datetime, date, timedelta, timezone
from functools import lru_cache
import spacy
import dateparser
import re
from langchain_ollama import ChatOllama
import uuid
from rapidfuzz import process, fuzz
from filelock import FileLock
from pathlib import Path
from collections import Counter

# Initialize Flask app
# app = Flask(__name__)
# app.config['SECRET_KEY'] = 'your-secret-key-here'  # Change in production
# app.config['SQLALCHEMY_DATABASE_URI'] = 'sqlite:///hotel_reservations.db'
# app.config['SQLALCHEMY_TRACK_MODIFICATIONS'] = False

context_sessions={}
history_bub = {}
def remove_common_phrases(x:list):
    
    split_items = [item.replace('-', ' ').split() for item in x]

    while True:
        # Count all word frequencies (case-insensitive)
        all_words = [word.lower() for sub in split_items for word in sub]
        counts = Counter(all_words)
        
        # Find the mode frequency
        mode = counts.most_common(1)[0][1]
        
        # Stop if mode == 1 (all unique)
        if mode == 1:
            break
        
        # Find all words that appear as frequently as the mode
        to_remove = {word for word, freq in counts.items() if freq == mode}
        
        # Remove them from every sublist
        split_items = [
            [word for word in sub if word.lower() not in to_remove]
            for sub in split_items
        ]

    # Join back to strings
    result = [' '.join(sub).strip() for sub in split_items if sub]
    return result


def convert_to_datetime(date_string):
    """
    Convert ISO 8601 date string to datetime object
    """
    try:
        # Parse the ISO format string with timezone
        dt = datetime.fromisoformat(date_string.replace("'", ""))
        dt = dt.date()
        return dt
    except Exception as e:
        print(str(e))
        return None
    
def validate_reservation_dates(checkin_date_str, checkout_date_str):
    
    # Convert strings to datetime objects
    
    checkin_date = convert_to_datetime(checkin_date_str)
    checkout_date = convert_to_datetime(checkout_date_str)
    
    print("checkin",type(checkin_date))
    print("checkout",type(checkout_date))
    
    # Get current date with timezone awareness
    current_date = datetime.now().date()
    
    # Remove time part for date comparison only
    checkin_date_only = checkin_date
    checkout_date_only = checkout_date
    current_date_only = current_date
    
    
    print("current",type(current_date_only))
    
    # Validation 1: Check-in should not be behind check-out

    if checkin_date_only >= checkout_date_only:
        return {
            'success': False,
            'message': 'Check-in date must be before check-out date'
        }
    
    # Validation 2: Both dates should be on or after today
    if checkin_date_only < current_date_only:
        return {
            'success': False,
            'message': 'Check-in date cannot be in the past'
        }
    
    if checkout_date_only < current_date_only:
        return {
            'success': False,
            'message': 'Check-out date cannot be in the past'
        }
    
    # Validation 3: Check-out shouldn't be over 6 months from check-in
    max_checkout_date = checkin_date_only + timedelta(days=180)  # Approximately 6 months
    
    if checkout_date_only > max_checkout_date:
        return {
            'success': False,
            'message': f'Check-out date cannot be more than 6 months after check-in date. Maximum allowed: {max_checkout_date}'
        }
    
    return {
        'success': True,
        'message': 'Dates are valid',
        'checkin_date': checkin_date,
        'checkout_date': checkout_date
    }
    

def datepicker(text:str, check_in, check_out):
    '''Retrieve date'''
    r = requests.post("http://localhost:8000/parse", 
                    data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"})
    checkin = check_in
    checkout = check_out
    try:
        values= r.json()[0].get('value',None)
        response_type = values.get('type',None)
        response_value = values.get('values',None)[0]
        response_dim = values.get('dim',None)
        response_grain = values.get('grain',None)
        if response_type == 'interval':
            checkin = response_value.get('from').get('value')
            futuredate = response_value.get('to').get('value')
            print(checkin, checkout)
            dt = datetime.fromisoformat(futuredate)
            previous_day = dt - timedelta(days=1)
            checkout = previous_day.strftime('%Y-%m-%d')
        if response_grain == 'day' and checkin is None:
            checkin = values.get('value')
        elif response_grain == 'day' and checkout is None:
            checkout = values.get('value')
            
    except Exception as e:
        print(str(e))
        
        return checkin, checkout
    if checkin:
        checkin = str(convert_to_datetime(checkin))
    if checkout:
        checkout = str(convert_to_datetime(checkout))
    return checkin, checkout
        
        

def extract_contact_info(text):
    # normalize whitespace
    txt = " ".join(text.split())

    # patterns
    email_re = re.compile(
        r"^(?!.*\.\.)"                              # no consecutive dots
        r"(?!\.)"                                   # local part can't start with dot
        r"[a-zA-Z0-9_%+-]+"                         # local part allowed chars
        r"(?:\.[a-zA-Z0-9_%+-]+)*"                  # dots allowed inside but not at start/end
        r"@"
        r"(?!-)[A-Za-z0-9-]+"                       # domain label can't start with hyphen
        r"(?:\.(?!-)[A-Za-z0-9-]+)*"                # additional labels
        r"\.[A-Za-z]{2,}$"                          # valid TLD (letters only, >=2 chars)
    )
    # allow spaces/dashes/parentheses; capture core digits
    phone_re = re.compile(
        r'(?:\+?\d{1,3})?[\s\-()]*'      # optional country code (+XX or +XXX)
        r'(?:\d{2,4}[\s\-()]*){2,4}\d+'  # groups of 2–4 digits, repeated, then final digits
    )
    # look for phrases "my name is", "name:", "this is"
    name_phrase_re = re.compile(r'(?:my name is|name is|name:|this is)\s+([A-ZÁ-ÖØ-öø-ÿ][\w\-\']+(?:\s+[A-ZÁ-ÖØ-öø-ÿ][\w\-\']+)*)', re.I)
    # fallback name regex (two or more words, allow hyphen/Unicode)
    fallback_name_re = re.compile(r'\b([A-ZÁ-ÖØ-öø-ÿ][\w\-\']+(?:\s+[A-ZÁ-ÖØ-öø-ÿ][\w\-\']+)+)\b')

    excluded_names = {"full board", "half board", "room only", "all inclusive"}

    # emails
    emails = email_re.findall(txt)

    # phones: find raw matches then normalize
    phone_matches = phone_re.findall(txt)
    phones = []
    for m in phone_matches:
        digits = re.sub(r'\D', '', m)  # remove non-digits

        # Sri Lanka-specific handling
        if len(digits) == 9 and digits.startswith('7'):  
            # e.g. 771234567 => +94 form
            phones.append("+94" + digits)
        elif len(digits) == 10 and digits.startswith('0'):
            phones.append(digits)
        elif len(digits) == 11 and digits.startswith('94'):
            phones.append("+" + digits)
        
        # Generic international handling
        elif m.strip().startswith("+") and 10 <= len(digits) <= 12 and not digits.startswith('94'):
            phones.append("+" + digits)   # already in +countrycode format
        elif not m.strip().startswith("+") and 10 <= len(digits) <= 12 and not digits.startswith('94'):
            phones.append("+" + digits)   # add missing '+'
        # else:
            # fallback: keep cleaned version
            # phones.append(digits)

    # names: prefer explicit phrases first
    name = None
    nm = name_phrase_re.search(txt)
    if nm:
        candidate = nm.group(1).strip()
        # filter out excluded phrases
        if candidate.lower() not in excluded_names:
            name = candidate.title()
    else:
        # fallback: find all and pick longest
        candidates = [c for c in fallback_name_re.findall(txt) if c.lower() not in excluded_names]
        if candidates:
            name = max(candidates, key=len).title()

    return {
        "name": name,
        "email": emails[0] if emails else None,
        "phone": phones[-1] if phones else None
    }
    
def map_field_to_value(user_query, field_mappings):
    """
    Maps a user query to the corresponding field value from field_mappings.
    
    Args:
        user_query (str): The user's input query/phrase
        field_mappings (dict): Dictionary mapping various phrases to field values
    
    Returns:
        str: The mapped field value or None if no match found
    """
    # Convert query to lowercase for case-insensitive matching
    query_lower = user_query.lower().strip()
    
    # Check for exact match first
    if query_lower in field_mappings:
        return field_mappings[query_lower]
    
    # Check for partial matches (if query contains any of the keys)
    for key, value in field_mappings.items():
        if query_lower in key or key in query_lower:
            return value
    
    # If no match found
    return ""

def get_room_type(room_cat_id):
    typeDict = [
        {"Id": 5, "Name": "Twin", "MaxHeadCount": 2, "IsApplicableForIBE": True, "Prefix": "TWN"},
        {"Id": 2, "Name": "Quadruple", "MaxHeadCount": 4, "IsApplicableForIBE": True, "Prefix": "QUD"},
        {"Id": 3, "Name": "Triple", "MaxHeadCount": 3, "IsApplicableForIBE": True, "Prefix": "TPL"},
        {"Id": 1, "Name": "Double", "MaxHeadCount": 2, "IsApplicableForIBE": True, "Prefix": "DBL"},
        {"Id": 4, "Name": "Single", "MaxHeadCount": 1, "IsApplicableForIBE": True, "Prefix": "SGL"}
    ]

    body = {
        "PropertyId": 1,
        "RoomCategoryId": room_cat_id
    }
    data = get_cached_api_data(
        "http://192.168.3.140:8078/api/external/roomtypes", 
        json.dumps(body, sort_keys=True)  # Serialize to JSON
    ).get('Data', [])
    
    prefixes = [entry['Name'] for entry in data]
    names ={}
    for roomtype in data:
        Prefix = roomtype.get("Prefix")
        for name in typeDict:
            if Prefix == name.get("Prefix"):
                roomname = name.get("Name")
                names[roomname] = roomtype.get('Id')
    print(data)
    return names 

def get_meal_plan(room_cat_id):
    body = {
        "PropertyId": 1,
        "RoomCategoryId": room_cat_id
    }
    data = get_cached_api_data(
        "http://192.168.3.140:8078/api/external/mealplans", 
        json.dumps(body, sort_keys=True)  # Serialize to JSON
    ).get('Data', [])
    print(data)
    # meal_plans={}
    # for d in data:
    #     meal_plans[d.get("Name")]=d.get("Id")
    return data


def check_availability(check_in, check_out):
    if isinstance(check_in, str):
        check_in = datetime.strptime(check_in, '%Y-%m-%d').date()
    if isinstance(check_out, str):
        check_out = datetime.strptime(check_out, '%Y-%m-%d').date()
    
    
    body = {
    "From": check_in.isoformat() ,
    "To": check_out.isoformat() ,
    "PropertyId": 1
}
    
    
    available_roomcategories=[]
    if available_roomcategories == []:
        data = get_cached_api_data(
            "http://192.168.3.140:8078/api/external/selectroomavailabilitysummary", 
            json.dumps(body, sort_keys=True)  # Serialize to JSON
        ).get('Data', [])
        available_roomcategories = data
    else: 
        data = available_roomcategories
    
    # return data 
    available_categories = {}
    try:
        for entry in data: # data:
            if entry['avalability'] > 0 and entry['avalRoomtype']:
                
                available_categories[entry['avalRoomtype']] = entry['roomCategoryId']
        print(available_categories)
        result = "\n".join(f"'- {item}'" for item in available_categories)
        
    except:
        return_string = "No Available Rooms For the selected date"
    return available_categories   

def update_reservation_from_phrases(user_input, change_state=False):
    """
    Update reservation details based on user input phrases.
    
    Args:
        user_input (str): User's request to change reservation
        reservation_details (dict): Current reservation details
    
    Returns:
        dict: Updated reservation details
    """
    changes_made = {'state':False, 'value':None}
    
    # Keywords for change actions
    change_actions = ['change', 'alter', 'modify', 'update', 'edit', 'switch', 'adjust']
    
    # Field mappings - what users might say vs actual dictionary keys
    field_mappings = {
        # Room related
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
        
        # Personal info
        'email': 'email',
        'email address': 'email',
        'phone': 'phone',
        'phone number': 'phone',
        'contact number': 'phone',
        'name': 'guest_name',
        'full name': 'guest_name',
        
        # Date related
        'date': 'check_in',
        'dates': ['check_in','check_out'],
        'check in': 'check_in',
        'check-in': 'check_in',
        'checkin': 'check_in',
        'checkout': 'check_out',
        'check out': 'check_out',
        'check-out': 'check_out',
        'arrival': 'check_in',
        'departure': 'check_out',
        'stay dates': ['check_in','check_out'],
        
        # Other details
        'guests': 'guests'
    }
    # Convert user input to lowercase for easier matching
    user_input_lower = user_input.lower()
    
    try:
        # Check if this is a change request
        is_change_request = any(action in user_input_lower for action in change_actions)
        best_match =map_field_to_value(user_input_lower, field_mappings)
        
        if is_change_request or change_state:
            print("change noted !")
            if best_match != "":
                print(best_match)
                return {'state':True, 'value':best_match}
            return {'state':True, 'value':None}
        
    except:
        print('change error')
    return changes_made


# Ollama Service Class
class OllamaService:
    def __init__(self, base_url="http://localhost:11434"):
        self.base_url = base_url
    
    def generate_response(self, model, messages, options=None):
        if options is None:
            options = {'temperature': 0.7, 'top_p': 0.9}
        
        payload = {
            'model': model,
            'messages': messages,
            'options': options,
            'stream': False
        }
        
        try:
            response = requests.post(
                f"{self.base_url}/api/chat",
                json=payload,
                timeout=240
            )
            response.raise_for_status()
            return response.json()
        except requests.exceptions.RequestException as e:
            print(f"Ollama API error: {e}")
            return self.get_fallback_response(messages)
    
    def get_fallback_response(self, messages):
        last_user_message = next(
            (msg['content'] for msg in reversed(messages) 
             if msg['role'] == 'user'), 
            ""
        )
        
        # Simple pattern matching fallback
        if any(word in last_user_message.lower() for word in ['hello', 'hi', 'hey']):
            return {'message': {'content': 'Hello! How can I help with your hotel reservation today?'}}
        elif any(word in last_user_message.lower() for word in ['thank', 'thanks']):
            return {'message': {'content': "You're welcome! Is there anything else I can help with?"}}
        else:
            return {'message': {'content': "I'm currently having trouble processing your request. Please try again or contact our staff directly for assistance."}}

# Initialize Ollama service
ollama_service = OllamaService()

# Cached API functions
@lru_cache(maxsize=32)
def get_cached_api_data(api_url, body_data_json):
    """Cached API call with JSON-serialized parameters"""
    body_data = json.loads(body_data_json)
    token_url = "http://192.168.3.140:8078/token"
    token_data = {'username': 'android', 'password': '@ndr0!D@12E45#', 'grant_type': 'password'}
    response = requests.post(token_url, data=token_data)
    
    if response.status_code != 200:
        return {"error": f"Token request failed: {response.status_code}"}
    
    access_token = response.json().get('access_token')
    headers = {'Authorization': f'Bearer {access_token}', 'Content-Type': 'application/json'}
    return requests.post(api_url, headers=headers, json=body_data).json()

@lru_cache(maxsize=32)
def get_room_rates(body_data_json):
    """Cached API call with JSON-serialized parameters"""
    api_url= 'http://192.168.3.140:8078/api/external/roomratecalculationforai'
    body_data = json.loads(body_data_json)
    token_url = "http://192.168.3.140:8078/token"
    token_data = {'username': 'AIexternalAPI', 'password': 'a1e@x$&n!l&12E', 'grant_type': 'password'}
    response = requests.post(token_url, data=token_data)
    
    if response.status_code != 200:
        return {"error": f"Token request failed: {response.status_code}"}
    
    access_token = response.json().get('access_token')
    headers = {'Authorization': f'Bearer {access_token}', 'Content-Type': 'application/json'}
    return requests.post(api_url, headers=headers, json=body_data).json()

@lru_cache(maxsize=32)
def create_reservation_api(body_data_json):
    """Cached API call with JSON-serialized parameters"""
    api_url= 'http://192.168.3.140:8078/api/external/createreservationforai'
    body_data = json.loads(body_data_json)
    token_url = "http://192.168.3.140:8078/token"
    token_data = {'username': 'AIexternalAPI', 'password': 'a1e@x$&n!l&12E', 'grant_type': 'password'}
    response = requests.post(token_url, data=token_data)
    
    if response.status_code != 200:
        return {"error": f"Token request failed: {response.status_code}"}
    
    access_token = response.json().get('access_token')
    headers = {'Authorization': f'Bearer {access_token}', 'Content-Type': 'application/json'}
    return requests.post(api_url, headers=headers, json=body_data).json()


class PhraseExtractor:
    def __init__(self, phrases, threshold=75, scorer=fuzz.WRatio):
        self.phrases = phrases
        self.threshold = threshold
        self.scorer = scorer
    
    def extract(self, text):
        """Extract phrases from text with fuzzy matching, returning only the best match"""
        best_phrase = None
        best_score = 0
        
        # Method 1: Direct phrase matching
        for phrase in self.phrases:
            score = self.scorer(phrase.lower(), text.lower())
            if score >= self.threshold and score > best_score:
                best_score = score
                best_phrase = phrase
        
        # Method 2: N-gram matching for better coverage
        words = text.split()
        max_phrase_length = max(len(phrase.split()) for phrase in self.phrases)
        
        for n in range(1, max_phrase_length + 1):
            for i in range(len(words) - n + 1):
                ngram = ' '.join(words[i:i + n])
                
                if len(ngram) < 3:  # Skip very short n-grams
                    continue
                
                best_match, score, _ = process.extractOne(
                    ngram, self.phrases, scorer=self.scorer
                )
                
                if score >= self.threshold and score > best_score:
                    best_score = score
                    best_phrase = best_match
        
        return True if best_phrase else False

    def extract_all(self, text):
        
        all_phrases = []
        # Method 1: Direct phrase matching
        # for phrase in self.phrases:
        #     score = self.scorer(phrase.lower(), text.lower())
        #     if score >= self.threshold and score > best_score:
        #         best_score = score
        #         best_phrase = phrase
        #         all_phrases.append({'phrase':best_phrase,'score':best_score})
        
        # Method 2: N-gram matching for better coverage
        words = text.split()
        max_phrase_length = max(len(phrase.split()) for phrase in self.phrases)
        
        for n in range(1, max_phrase_length + 1):
            for i in range(len(words) - n + 1):
                ngram = ' '.join(words[i:i + n])
                
                if len(ngram) < 3:  # Skip very short n-grams
                    continue
                
                best_match, score, _ = process.extractOne(
                    ngram, remove_common_phrases(self.phrases), scorer=self.scorer
                )
                # print(ngram)
                # print(best_match,score)
                
                if score >= self.threshold:
                    all_phrases.append({'phrase':self.phrases[_],'score':score})
        distinct_keys = []
        for element in all_phrases:
            key = element.get('phrase')
            if key not in distinct_keys:
                distinct_keys.append(key)
        return distinct_keys
        
    def extract_with_score(self, text):
        """Extract the best matching phrase along with its score"""
        best_phrase = None
        best_score = 0
        
        # Method 1: Direct phrase matching
        for phrase in self.phrases:
            score = self.scorer(phrase.lower(), text.lower())
            if score >= self.threshold and score > best_score:
                best_score = score
                best_phrase = phrase
        
        # Method 2: N-gram matching for better coverage
        words = text.split()
        max_phrase_length = max(len(phrase.split()) for phrase in self.phrases)
        for index,phrase in enumerate(remove_common_phrases(self.phrases)):
            print(phrase)
            text_lower = text.lower().split()
            if phrase.lower() in text_lower:
                best_score = 99
                best_phrase = self.phrases[index]
                print("dwadwad")
            
            
        for n in range(1, max_phrase_length + 1):
            for i in range(len(words) - n + 1):
                ngram = ' '.join(words[i:i + n])
                
                if len(ngram) < 3:  # Skip very short n-grams
                    continue
                
                best_match, score, _ = process.extractOne(
                    ngram, self.phrases, scorer=self.scorer
                )
                
                if score >= self.threshold and score > best_score:
                    best_score = score
                    best_phrase = best_match
        
        return (best_phrase, best_score) if best_phrase else (None, 0)

def suggest_rooms(guest_count):
    capacities = {
        "Quadraple": 4,
        "Triple": 3,
        "Double": 2,
        "Single": 1
    }

    result = {key: 0 for key in capacities}

    # Greedy largest-first approach
    remaining = guest_count
    for room, cap in capacities.items():
        result[room] = remaining // cap
        remaining = remaining % cap

    # Fix inefficient leftovers (examples: 1 left after triples)
    # Try alternative combos to minimize rooms
    def total_rooms(combo):
        return sum(combo.values())

    best = result.copy()

    # brute adjust the last few guests by trying all possible swaps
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
                    "Single": remaining_try  # fill remainder with singles
                }

                # must cover all guests
                guests_covered = (
                    q*4 + t*3 + d*2 + remaining_try*1
                )
                if guests_covered != guest_count:
                    continue

                if total_rooms(temp) < total_rooms(best):
                    best = temp.copy()

    return best

class ReservationDetails:
    def __init__(self, session):
        self.session = session
        self.check_in = None
        self.check_out = None
        self.room_category = []
        self.past_convo = None
        self.past_intent = None
        self.room_type = []
        self.meal_plan = []
        self.room_category_id = None
        self.room_type_id = None
        self.meal_plan_id = None
        self.guests = None
        self.guest_name = None
        self.no_of_rooms = 1
        self.no_of_guests = 1
        self.tempo_res = {
            'room_category':None,
            'room_type':None,
            'meal_plan':None,
            'no_of_rooms':None,
            'no_of_guests':None
        }
        self.rooms = []
        self.phone = None
        self.email = None
        self.user_confirmation = False
        self.reservation_status = False
        self.change_state = False
        self.reservation_id = None
        self.confirmation_url =None
        self.room_rate = 0
    
    def change_room_count(self, value):
        self.no_of_rooms = value
    
    def change_val(self, key):
         match key:
                case 'check_in':
                    self.check_in = None
                    self.check_out = None
                    self.change_state = False
                case 'check_out':
                    self.check_out = None
                    self.change_state = False
                case 'room_category':
                    self.room_category =None
                    self.change_state = False
                case 'room_type':
                    self.room_type = None
                    self.change_state = False
                case 'meal_plan':
                    self.meal_plan = None
                    self.change_state = False
                case 'guest_name':
                    self.guest_name = None
                    self.change_state = False
                case 'phone':
                    self.phone = None
                    self.change_state = False
                case 'email':
                    self.email = None
                    self.change_state = False
                case _ :
                    print("what do you want to change")
                    
    def validate_reservation(self):
        if self.check_in is None or self.check_out is None:
            return False
        if self.room_category is None or self.room_type is None or self.meal_plan is None:
            return False
        print('rooms given')
        if self.guest_name is None or self.phone is None or self.email is None:
            return False
        if self.change_state:
            return False
        self.reservation_status = True
        return True
    
    # -----------------------------
    # Validate date consistency   -
    # -----------------------------
    def checkDates(self):
        if not self.check_in:
            return {'state': False, 'value': 'Please provide the check-in date to continue the reservation.'}
        if not self.check_out:
            
            return {'state': False, 'value': f'For the given check-in date ({self.check_in}), please provide the check-out date.'}

        print("check_in:", self.check_in)
        print("check_out:", self.check_out)

        validation = validate_reservation_dates(self.check_in, self.check_out)
        if not validation.get('success'):
            self.check_in = None
            self.check_out = None
            return {'state': False, 'value': validation.get('message')}

        return {'state': True, 'value': f'Check-in and check-out dates given:\n{self.check_in}\n{self.check_out}'}

    # -----------------------------
    # Capture and update dates
    # -----------------------------
    def capture_dates(self, text):
        change_state = update_reservation_from_phrases(text)
        check_in, check_out = datepicker(text, self.check_in, self.check_out)

        

        date_state = self.checkDates()
        if date_state.get('state'):
            return date_state

        # Fallback: update dates again if initial validation failed
        self.check_in= check_in
        self.check_out = check_out
        
        try:
            r = requests.post("http://localhost:8000/parse", 
                  data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"})
            no_of_stay = 0
            if r:
                for request in r.json():
                    try:
                        dimension = request.get('dim')
                        if dimension == "number" or dimension == "duration":
                            no_of_stay = request.get('value').get('value')
                            break
                    except Exception as e:
                        print(str(e))
                        pass
                        
            
            night_words = ["nights", 'night']
            day_words = ["day", "days"]
            if check_in is not None and check_out is None and no_of_stay != 0:
                if any(word in text.split() for word in night_words):
                    self.check_out = datetime.strftime((dateparser.parse(check_in)+ timedelta(days=no_of_stay)),'%Y-%m-%d')
                if any(word in text.split() for word in day_words):
                    self.check_out = datetime.strftime((dateparser.parse(check_in)+ timedelta(days=no_of_stay)),'%Y-%m-%d')
        except Exception as e:
            print(str(e))
        return self.checkDates()

    def first_detections(self, text):
        
        room_state= get_number(text)
        no_of_rooms= self.no_of_rooms
        no_of_guests= self.no_of_guests
        
        if room_state.get('type')=='room':
            no_of_rooms = room_state.get('value')
        if room_state.get('type') == 'guest':
            no_of_guests = room_state.get('value')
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
        
            
        
    
    # -----------------------------
    # Capture room, type, and meal plan
    # -----------------------------
    def capture_room(self, text):
        if not self.check_in or not self.check_out:
            return self.capture_dates(text)
        
        # Determine which options to load
        rooms = self.rooms
        room_count = self.no_of_rooms
             
        for i in range(room_count):
            if len(self.room_category) != room_count:
                phrases_to_find = check_availability(self.check_in, self.check_out)
                extractor = PhraseExtractor(list(phrases_to_find.keys()), threshold=75)
                extracted_results = extractor.extract_with_score(text)
                extracted_value = extracted_results[0] if extracted_results else None
                if extracted_value in list(phrases_to_find.keys()):
                    self.room_category.append({extracted_value:phrases_to_find[extracted_value]})
                    # self.room_category_id = phrases_to_find[extracted_value]
                    return {'state': False, 'value': f'Please confirm the Room Category of room {len(self.room_category)}: {str(extracted_value)}'}
                return {'state': False, 'value':f'Choose a Room Category for the room {len(self.room_category)+1},from the following list: '+ str(list(phrases_to_find.keys()))}
        
            if len(self.room_type) != room_count:
                for category in self.room_category:
                    phrases_to_find = list(get_room_type(list(category.values())[0]).keys())[0]
                    extractor = PhraseExtractor(phrases_to_find, threshold=75)
                    extracted_results = extractor.extract_with_score(text)
                    extracted_value = extracted_results[0] if extracted_results else None
                    print("Extracted:", extracted_results)
                    
                    if extracted_value in list(phrases_to_find.keys()):
                        self.room_type.append({extracted_value:phrases_to_find[extracted_value]})
                        
                        return {'state': False, 'value': f'Please confirm your bedding type: {str(extracted_value)}'}
                    return {'state': False, 'value':f'for the {category} room category, Choose the bedding type from the following: '+ str(list(phrases_to_find.keys()))}

            if len(self.meal_plan) != room_count:
                for category in self.room_category:
                    phrases_to_find = list(get_meal_plan(list(category.values())[0]).keys())[0]
                    extractor = PhraseExtractor(phrases_to_find, threshold=75)
                    extracted_results = extractor.extract_with_score(text)
                    extracted_value = extracted_results[0] if extracted_results else None
                    print("Extracted:", extracted_results)
                    
                    if extracted_value in list(phrases_to_find.keys()):
                        self.meal_plan.append({extracted_value:phrases_to_find[extracted_value]}) 
                    return {'state': False, 'value': f'Please confirm your meal Type: {str(extracted_value)}'}
                return {'state': False, 'value':f'for the {category}, choose a meal plan from the following:'+ str(list(phrases_to_find.keys()))}
            
            room = {'RoomCategoryId': list(self.room_category[i].values())[0], 'RateCodeHeaderId':10, 'RoomTypeId':list(self.room_type[i].values())[0], 'MealPlanId':list(self.meal_plan[i].values())[0], 'NoOfRooms':1}
            print("ROOM\n\n\n",room)
            self.rooms.append(room)
        
            
        return {'state': True, 'value': 'All details captured. Proceed to contact info.'}
    
    
    def get_contact(self,text):
        try:
            r = requests.post("http://localhost:8000/parse", 
                    data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"})
            
            response = r.json()[0]
            info_type = response.get('dim', '')
        except Exception as e:
            print(str(e))
            response ={}
            info_type = ''
            
        if self.guest_name is None:
            external = extract_contact_info(text)
            name = external.get('name')
            if name is None:
                return {'state':False, 'value':'Please Provide the guest first and last name (first letter of each name should be capital)'}
            self.guest_name = name
        if self.phone is None:
            if info_type is not None and info_type == 'phone-number':
                self.phone = response.get('value').get('value')
            else:
                return {'state':False, 'value':'please provide telephone'}
        if self.email is None:
            if info_type is not None and info_type == 'email':
                print(response.get('value').get('value'))
                self.email = response.get('value').get('value')
            else:
                return {'state':False, 'value':'please provide email'}
            
        print("this has nothing to do")
        return {'state': True, 'value':'contact successfully extracted, do you want to proceed with room rates'}
    
    def get_roomrates(self):
        checkin = self.check_in
        checkout = self.check_out
        
        guest_num = self.no_of_guests
        rooms= self.rooms
        user_id = self.session
        Total_Sum=0
        Tot_details=[]
        room_number = 1
        for room in rooms:
            room_cat = room.get('room_category_id')
            room_type = room.get('room_type_id')
            meal_plan = room.get("meal_plan_id")
            body ={
                    "CountryCode":"LKA",
                    "Arrival": str(checkin),
                    "Departure":str(checkout),
                    "RoomCategoryId":room_cat,
                    "MealPlanId":meal_plan,
                    "RoomTypeId":room_type,
                    "PropertyCode":"ABR",
                    "Uuid":user_id
                }
            try:
                room_rates = get_room_rates(json.dumps(body))
                TotalPrice = 0
                print(room_rates)
                for rate in room_rates.get('Data', []):
                    TotalPrice += rate.get('RoomRate',0)
                Tot_details.append({})
                Total_Sum +=TotalPrice
            except Exception as e:
                return {'state':False,'value':"Internal System Error has occured while calculating the room rates."+str(e)}
        
        if TotalPrice == 0:
            return {'state':False,'value':'There has been an issue on Calculating room rates please contact the Hotel for more details.'}
        self.room_rate = TotalPrice
        return {'state':True,'value':f"Ask the User to Confirm the following Room Rate and other details of their reservation: {TotalPrice}"}
        
    def create_reservation(self):
        checkin = self.check_in
        checkout = self.check_out
        
        guest_num = self.no_of_guests
        user_id = self.session
        rooms = self.rooms
        try:
            
            crt_body = {
                "CountryCode":"LKR",
                "Arrival": str(checkin),
                "Departure":str(checkout),
                "Rooms":rooms,
                "Uuid": user_id,
                "PropertyCode":"ABR",
                "Remarks":"Reservation created by external api 5 AI-reservationbot_ new",
                "NoOfAdults":guest_num,
                "NoOfKids":0
            }
            print("reservation initiated")
            
            
        
            create_res = create_reservation_api(json.dumps(crt_body))
            print(create_res)
            if create_res.get('HttpCode') == '200':
                print("Reservation placed")
                res_data = create_res.get('Data',{})
                reservation_id = res_data.get('ReservationNo')
                g_reservation_id = res_data.get('GroupReservationNo')
                confirmation_url = res_data.get('ConfirmationUrl')
                print(confirmation_url)
                
                return {'state':True,'value':f'reservation id: {reservation_id}', 'Confirmation URL': f'{confirmation_url}'}
            else:
                return {'state':False, 'value': 'An error Occured while creating reservation'}
        except Exception as e:
            print(str(e))
            return {'state':False, 'value': 'An error Occured while creating reservation'}



def get_all_categories():
    """Cached API call with JSON-serialized parameters"""
    api_url= 'http://192.168.3.140:8078/api/external/roomcategories'
    body_data = {
    "PropertyId":1
    }
    
    try:
        data = get_cached_api_data(api_url,json.dumps(body_data,sort_keys=True)).get('Data', [])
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
        data = get_cached_api_data(api_url,json.dumps(body_data,sort_keys=True)).get('Data', [])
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


def get_all_plans():
    """Cached API call with JSON-serialized parameters"""
    api_url= 'http://192.168.3.140:8078/api/external/mealplans'
    body_data = {
    "PropertyId":1
    }
    
    try:
        data = get_cached_api_data(api_url,json.dumps(body_data,sort_keys=True)).get('Data', [])
        room_categories=[]
        for d in data:
            room_categories.append(d.get('Name'))
        return room_categories
    except Exception as e:
        return {'error':str(e)}

#  def handle_session(session_id, text):
#     current_session = context_sessions.get(session_id, ReservationDetails(session_id))
#     print( vars(current_session))
#     date_state = current_session.capture_dates(text)
    
#     change_state = update_reservation_from_phrases(text)
        
#     if change_state.get('state') or current_session.change_state:
#         change_key = change_state.get('value')
#         current_session.change_state = True
#         match change_key:
#             case 'check_in':
#                 current_session.check_in = None
#                 current_session.check_out = None
#                 current_session.change_state = False
#             case 'check_out':
#                 current_session.check_out = None
#                 current_session.change_state = False
#             case 'room_category':
#                 current_session.room_category =None
#                 current_session.change_state = False
#             case 'room_type':
#                 current_session.room_type = None
#                 current_session.change_state = False
#             case 'meal_plan':
#                 current_session.meal_plan = None
#                 current_session.change_state = False
#             case 'guest_name':
#                 current_session.guest_name = None
#                 current_session.change_state = False
#             case 'phone':
#                 current_session.phone = None
#                 current_session.change_state = False
#             case 'email':
#                 current_session.email = None
#                 current_session.change_state = False
#             case _ :
#                 print("no case found")
        
    
#     if date_state.get('state') is False:
#         context_sessions[session_id]= current_session
        
#         return str(date_state.get('value'))
#     print('dateCleared')
#     room_state = current_session.capture_room(text)
#     # Out_direct["Dates"]= str(current_session.check_in)+" - "+ str(current_session.check_out)
#     if room_state.get('state') is False:
#         context_sessions[session_id]= current_session
#         return str(room_state.get('value'))
    
#     contacts = current_session.get_contact(text)

#     if contacts.get('state') is False:
#         context_sessions[session_id]= current_session
#         print('this is in handlers end')
#         return str(contacts.get('value'))
    
#     room_rates = current_session.get_roomrates()
    
#     if room_rates.get('state') is False:
#         context_sessions[session_id]= current_session
#         return str(room_rates.get('value'))
    
#     context_sessions[session_id]= current_session
#     print(context_sessions)
#     if current_session.user_confirmation is False:
#         confirm_phrases = ["confirm","yes","yh", "yeah", "go ahead", "accept"]
#         extractor = PhraseExtractor(list(confirm_phrases), threshold=80)
#         extracted_results = extractor.extract(text)
#         if extracted_results:
#             current_session.user_confirmation =True
            
#             return "show the user the full reservation details"
#         return "please confirm the Current reservation details"
#     res_state = current_session.create_reservation()
#     if res_state.get('state'):
#         return res_state.get('value')
    
#     return res_state.get('value')


def detect_ALL(text,reservation_details=None):
    if not reservation_details:
        reservation_details={
        "check_in" : None,
        "check_out" : None,
        "number_of_guests" : 0,
        "guest_name" : None,
        'no_of_rooms' : 0,
        "rooms" : [],
        "phone" : None,
        "email" : None,
        "user_confirmation" :False,
        "reservation_status" : False,
        "change_state": False,
        "reservation_id" : None,
        "confirmation_url" :None,
        "room_rate" : 0,
        "response":""
    }
    # try:
    #     r = requests.post("http://localhost:8000/parse", 
    #               data={"text": text, "locale": "en_US", "tz": "Asia/Colombo"}).json()
    # except Exception as e:
    #     print(str(e))
    #     return None
    check_in,check_out = datepicker(text=text,check_in=reservation_details.get("check_in"), check_out=reservation_details.get("check_out") )
    room_state= get_number(text)
    no_of_rooms=0
    no_of_guests=0
    rooms = reservation_details.get('rooms')
    if room_state.get('type')=='room':
        no_of_rooms = room_state.get('value')
    if room_state.get('type') == 'guest':
        no_of_guests = room_state.get('value')
    
    roomtype_extractor =PhraseExtractor(phrases=get_all_types(),threshold=70)
    roomcategory_extractor = PhraseExtractor(phrases = get_all_categories(),threshold=70)
    # mealplan_extractor = PhraseExtractor(phrases=get_all_plans())
    
    
    categories = roomcategory_extractor.extract_all(text=text)
    room_types = roomtype_extractor.extract_all(text=text)
    
    if categories:
        for category in categories:
            rooms.append({"room_category":category})
            
    no_of_rooms = len(reservation_details.get("rooms"))
    
    reservation_details["rooms"]= rooms
    reservation_details["no_of_rooms"]= no_of_rooms
    reservation_details["no_of_guests"]= no_of_guests
    reservation_details["check_in"]= check_in
    reservation_details["check_out"]= check_out
    
    return reservation_details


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

# def main():
#     print("Make Hotel Reservation here...")
#     current_session = ReservationDetails("0011")
#     while True:
#         user_input = input("Ask for reservations here: ")
#         if user_input == "exit":
#             break
#         date_state = current_session.capture_dates(user_input)
        
#         change_state = update_reservation_from_phrases(user_input)
            
#         if change_state.get('state') or current_session.change_state:
#             change_key = change_state.get('value')
#             current_session.change_state = True
#             current_session.change_val(change_key)
#             continue
            
            
        
#         if date_state.get('state') is False:
#             # context_sessions[session_id]= current_session
            
#             print(str(date_state.get('value')))
#             continue
#         print('dateCleared')
#         room_state = current_session.capture_room(user_input)
#         # Out_direct["Dates"]= str(current_session.check_in)+" - "+ str(current_session.check_out)
#         if room_state.get('state') is False:
#             # context_sessions[session_id]= current_session
#             print(str(room_state.get('value')))
#             continue
        
#         contacts = current_session.get_contact(user_input)

#         if contacts.get('state') is False:
#             # context_sessions[session_id]= current_session
#             print('this is in handlers end')
#             print(str(contacts.get('value')))
#             continue
        
#         if current_session.guests == 1 and current_session.user_confirmation is False:
#             confirm_phrases = ["confirm","yes","yh", "yeah", "go ahead", "accept"]
#             extractor = PhraseExtractor(list(confirm_phrases), threshold=80)
#             extracted_results = extractor.extract(user_input) # gives TRUE or FALSE if exists
#             numbers = get_number(text=user_input)
#             number_val = numbers.get('value')
#             number_type = numbers.get('type')
            
#             if extracted_results:
#                 current_session.user_confirmation =True
#             elif number_type == 'guest':
#                 given_room_type = current_session.room_type
#                 headfuq= {
#                     "Double":2,
#                     "Twin":2,
#                     "Single":1,
#                     "Triple":3,
#                     "Quadraple":4
#                     }
#                 available_room_types = current_session.get_room_type(current_session.room_category_id)
#                 if given_room_type in list(headfuq.keys()):
#                     tot_guest = headfuq.get(given_room_type)
#                     if tot_guest<= number_val:
#                         current_session.guests = number_val
                    
                
                
                
#             else:
#                 print("please tell us how many guests will be attending or please give the number of rooms to book")
#                 continue
        
#         room_rates = current_session.get_roomrates()
        
#         if room_rates.get('state') is False:
#             # context_sessions[session_id]= current_session
#             print(str(room_rates.get('value')))
#             continue
        
        
#         if current_session.user_confirmation is False:
#             confirm_phrases = ["confirm","yes","yh", "yeah", "go ahead", "accept"]
#             extractor = PhraseExtractor(list(confirm_phrases), threshold=80)
#             extracted_results = extractor.extract(user_input)
#             if extracted_results:
#                 current_session.user_confirmation =True
                
#                 print("show the user the full reservation details")
#                 continue
#             print("please confirm the Current reservation details")
#             continue
        
        
#         res_state = current_session.create_reservation()
#         if res_state.get('state'):
#             print(res_state.get('value'))
#             continue
        
#         print(res_state.get('value'))
#         continue
#     print(vars(current_session))


def handle_session(session_id, text):
    current_session = context_sessions.get(session_id, ReservationDetails(session_id))
    print(vars(current_session))
    
    # tempo = detect_ALL(text,vars(current_session))
    change_state = update_reservation_from_phrases(text)
    current_session.first_detections(text)
    Out_direct={}
    
    if change_state.get('state') or current_session.change_state:
        change_key = change_state.get('value')
        current_session.change_state = True
        match change_key:
            case 'check_in':
                current_session.check_in = None
                current_session.check_out = None
                current_session.change_state = False
            case 'check_out':
                current_session.check_out = None
                current_session.change_state = False
            case 'room_category':
                current_session.room_category =None
                current_session.change_state = False
            case 'room_type':
                current_session.room_type = None
                current_session.change_state = False
            case 'meal_plan':
                current_session.meal_plan = None
                current_session.change_state = False
            case 'guest_name':
                current_session.guest_name = None
                current_session.change_state = False
            case 'phone':
                current_session.phone = None
                current_session.change_state = False
            case 'email':
                current_session.email = None
                current_session.change_state = False
            case _ :
                print("no case found")
                if "yes" in text.lower().split():
                    return "Are you sure you want to change your reservation details? What do you like to change in your details"
                if "no" in text.lower().split():
                    current_session.change_state= False
        
    date_state = current_session.capture_dates(text)
    if date_state.get('state') is False:
        context_sessions[session_id]= current_session
        
        return str(date_state.get('value'))
    print('dateCleared')
    
    room_count = context_sessions.get("no_of_rooms")
    check_for_rooms = get_number(text)
    
    if room_count == 0:
        current_session.change_room_count(1)
        return "How many rooms or guests should be included in the booking?"
    
    room_state = current_session.capture_room(text)
    # Out_direct["Dates"]= str(current_session.check_in)+" - "+ str(current_session.check_out)
    if room_state.get('state') is False:
        context_sessions[session_id]= current_session
        return str(room_state.get('value'))
    
    contacts = current_session.get_contact(text)

    if contacts.get('state') is False:
        context_sessions[session_id]= current_session
        print('this is in handlers end')
        return str(contacts.get('value'))
    
    room_rates = current_session.get_roomrates()
    
    if room_rates.get('state') is False:
        context_sessions[session_id]= current_session
        return str(room_rates.get('value'))
    
    context_sessions[session_id]= current_session
    print(context_sessions)
    if current_session.user_confirmation is False:
        confirm_phrases = ["confirm","yes","yh", "yeah", "go ahead", "accept"]
        extractor = PhraseExtractor(list(confirm_phrases), threshold=80)
        extracted_results = extractor.extract(text)
        if extracted_results:
            current_session.user_confirmation =True
            
            return "show the user the full reservation details"
        return "please confirm the Current reservation details"
    res_state = current_session.create_reservation()
    if res_state.get('state'):
        return res_state.get('value')
    
    return res_state.get('value')


def parse_llm_response(response):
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
    """Extract JSON from LLM response using regex"""
    # Method 1: Look for JSON pattern between curly braces
    
    try:
        return json.loads(response_text)
    except json.JSONDecodeError:
        # If first attempt fails, try cleaning the string
        json_str = response_text.replace("'", '"')  # Replace single quotes with double quotes
        json_str = re.sub(r',\s*}', '}', json_str)  # Remove trailing commas
        json_str = re.sub(r',\s*]', ']', json_str)
        return json.loads(json_str)
    



def generate_structured_response(text,session_id,current_details=None):
    '''power to the llm'''
    if current_details == None:
        current_details = {
            'check_in': None,
            'check_out': None,
            'guests': None,
            'guest_name': None,
            'no_of_rooms': 0,
            'rooms': [
                    {
                        "room_category":None,
                        "room_type":None,
                        "meal_plan":None
                    }
                ],
            'phone': None,
            'email': None,
            'user_confirmation': False,
            'room_rate': 0,
            'confirmation_url': None,
            "system_instruction":None,
            "response":None
        }
    instruction = current_details.get("system_instruction")
    system_prompt=f"""
    You are a Hotel Reservation Assistant.

    Your task each turn is to:
    1. Read the text inside system_instruction.
    2. Understand the requirement, rule, or question provided there.
    3. Rewrite that system_instruction in a polite, natural way.

    Strict Behaviour Rules:
    - Only use information that appears inside system_instruction or has been confirmed previously in the conversation.
    - Your “response” must always contain a polite, human-like message based strictly on the instruction.
    - Stay on-topic and maintain a hotel-assistant tone.

    Your role is to smoothly continue the reservation process by transforming system_instruction into a friendly question or message for the user.
    
    system_instruction:{instruction}

    """
    conversation_history = history_bub.get(session_id,[])
    messages = [{'role':'user', 'content': text},{'role': 'system', 'content': system_prompt}]
    conversation_history.extend(messages)  # Last 3 exchanges for context
    print(f"\nThese were the messages\n\n{messages}\n\n")

    llm = ChatOllama(
        model="qwen3:1.7b",
        temperature=0.2,
        top_p=0.9,
        top_k=40,
        presence_penalty=0.0,
        max_tokens = 800,
        repeat_penalty=1.2,
        seed=42
    )
    response = llm.invoke(conversation_history)
    # response_now, think = parse_llm_response(response.content)
    response_now = response.content
    # print(think)
    print(response_now)
    # try:
    #     response_json = get_json(response_now)
    # except Exception:
    #     response_json = json.loads(response_now)
    # response_now = extract_json_from_response(response_now)
    messages.append({'role':'assistant', 'content':response_now})
    # filtered = [m for m in messages if m.get('role') != 'system']
    history_bub[session_id]= messages
    training_messages = {'messages':messages}
    return response_now

def get_json(json_string):
  # 1. Extract the content between the triple-backticks using regex
  match = re.search(r"```json(.*?)```", json_string, re.DOTALL)
  if not match:
    try:
        data = ast.literal_eval(match)
        return data
    except:
        raise ValueError("JSON block not found")

  block = match.group(1).strip()

  # 2. Convert to Python dictionary (since it uses None/False)
  data = ast.literal_eval(block)

  print(data)
  return data

# llm based    
def main():
    session_id = "003"
    while True:
        user_message = input("")
        if user_message =='x':
            break
        session_response = handle_session(session_id, user_message)
        
        res_details= vars(context_sessions.get(session_id))
        current_details = {
            'check_in': res_details.get("check_in"),
            'check_out': res_details.get("check_out"),
            'guests': res_details.get("guests"),
            'guest_name': res_details.get("guest_name"),
            'no_of_rooms': res_details.get("no_of_rooms"),
            'rooms': res_details.get("rooms"),
            'phone': res_details.get("phone"),
            'email': res_details.get("email"),
            'user_confirmation': res_details.get("user_confirmation"),
            'room_rate': res_details.get("room_rate"),
            'confirmation_url': res_details.get("confirmation_url"),
            "system_instruction":session_response,
            "response": ""
        }
        print(current_details)
        return_values = generate_structured_response(text=user_message, current_details= current_details, session_id= session_id)
        # updated_context = context_sessions[session_id]
        
        # updated_context.user_confirmation = return_values.get("user_confirmation",None)
        # updated_context.guest_name = return_values.get("guest_name",None)
        
        try:
            print(str(return_values))
        except:
            print(current_details.get("system_instruction"))
    

if __name__ == "__main__":
    main()