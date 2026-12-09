import os
import zipfile
import xml.etree.ElementTree as ET
import re
import requests
import json
import time
import logging
import pdfplumber  # type: ignore
from flask import current_app

logging.basicConfig(level=logging.DEBUG)

MODEL_NAME = 'multi-qa-mpnet-base-dot-v1'
_model = None
_sentence_transformer_util = None


def _generated_text(payload):
    if isinstance(payload, list) and payload and isinstance(payload[0], dict):
        text = payload[0].get('generated_text')
    elif isinstance(payload, dict):
        text = payload.get('generated_text')
    else:
        text = None
    if not isinstance(text, str) or not text.strip():
        raise ValueError('AI provider returned an unsupported response.')
    return text


def _ai_request_log(message, error):
    response = getattr(error, 'response', None)
    status_code = getattr(response, 'status_code', None)
    logging.warning('%s (status=%s, error=%s)', message, status_code or 'n/a', type(error).__name__)


def get_model():
    """Load local embeddings only when explicitly enabled; otherwise use lexical scoring."""
    global _model, _sentence_transformer, _sentence_transformer_util
    if _model is None:
        if os.environ.get('ENABLE_LOCAL_EMBEDDINGS', '').lower() != 'true':
            _model = False
            return None
        try:
            from sentence_transformers import SentenceTransformer, util  # type: ignore
            _sentence_transformer = SentenceTransformer
            _sentence_transformer_util = util
            _model = _sentence_transformer(MODEL_NAME)
        except Exception as exc:
            logging.warning("SentenceTransformer model could not be loaded: %s. Falling back to lexical similarity.", exc)
            _model = False
    return _model if _model is not False else None

def create_upload_folders(app):
    """
    Creates the necessary upload folders for CVs and profile photos.
    If the folders already exist, it does nothing.

    Args:
        app (Flask): The Flask application instance.
    """
    os.makedirs(app.config['UPLOAD_FOLDER_CV'], exist_ok=True)
    os.makedirs(app.config['UPLOAD_FOLDER_PHOTOS'], exist_ok=True)

def allowed_file(filename, allowed_extensions):
    """
    Checks if a given filename has an allowed extension.

    Args:
        filename (str): The name of the file to check.
        allowed_extensions (set): A set of allowed file extensions.

    Returns:
        bool: True if the file has an allowed extension, False otherwise.
    """
    return '.' in filename and filename.rsplit('.', 1)[1].lower() in allowed_extensions


def extract_resume_text(file_path, filename=None):
    """Extract plain text from PDF, TXT, or DOCX files for screening."""
    is_path = isinstance(file_path, (str, os.PathLike))
    source_name = os.fspath(file_path) if is_path else filename or ''
    ext = os.path.splitext(source_name)[1].lower()
    if ext == '.txt':
        if is_path:
            with open(file_path, 'r', encoding='utf-8', errors='ignore') as handle:
                return handle.read()
        return file_path.read().decode('utf-8', errors='ignore')

    if ext == '.pdf':
        with pdfplumber.open(file_path) as pdf:
            return '\n'.join(page.extract_text() or '' for page in pdf.pages)

    if ext == '.docx':
        try:
            with zipfile.ZipFile(file_path) as zf:
                xml = zf.read('word/document.xml')
            root = ET.fromstring(xml)
            ns = {'w': 'http://schemas.openxmlformats.org/wordprocessingml/2006/main'}
            texts = [node.text for node in root.iterfind('.//w:t', ns) if node.text]
            return ' '.join(texts)
        except Exception as exc:
            logging.warning('DOCX extraction failed: %s', exc)
            return ''

    return ''


def preprocess_text(text):
    """
    Preprocesses the input text by removing unwanted characters and normalizing spaces.

    Args:
        text (str): The text to preprocess.

    Returns:
        str: The cleaned and normalized text.
    """
    text = re.sub(r'\s+', ' ', text)  
    text = re.sub(r'[^\w\s]', '', text)  
    return text

def compute_similarity(cv_text, job_description):
    """
    Computes the cosine similarity between the CV text and job description.

    Args:
        cv_text (str): The text from the candidate's CV.
        job_description (str): The text from the job description.

    Returns:
        float: The cosine similarity score between the CV and job description.
    """
    cv_text = preprocess_text(cv_text)
    job_description = preprocess_text(job_description)

    model = get_model()
    if model is None:
        cv_tokens = set(re.findall(r'\w+', cv_text.lower()))
        job_tokens = set(re.findall(r'\w+', job_description.lower()))
        if not cv_tokens or not job_tokens:
            return 0.0
        overlap = len(cv_tokens & job_tokens)
        union = len(cv_tokens | job_tokens)
        return round((overlap / union) if union else 0.0, 4)

    embeddings_cv = model.encode(cv_text, convert_to_tensor=True)
    embeddings_job_desc = model.encode(job_description, convert_to_tensor=True)

    similarity_score = _sentence_transformer_util.cos_sim(embeddings_cv, embeddings_job_desc)

    return similarity_score.item()

def evaluate_cv(cv_text, job_description, threshold = 0.5):
    """
    Evaluates the CV against the job description using the similarity score.

    Args:
        cv_text (str): The text from the candidate's CV.
        job_description (str): The text from the job description.
        threshold (float): The similarity threshold to determine a match.

    Returns:
        bool: True if the similarity score is above the threshold, False otherwise.
    """
    similarity = compute_similarity(cv_text, job_description)
    logging.info(f"Similarity score: {similarity:.2f}")

    return similarity > threshold, similarity


def rank_resume_comparison(candidates, job_description):
    """Rank selected applications using the existing resume-match signals.

    The function accepts plain dictionaries so it can later be reused for a
    whole applicant pool without coupling bulk screening to Flask models.
    """
    job_terms = set(re.findall(r'[a-zA-Z][a-zA-Z+#.-]{2,}', job_description.lower()))
    education_terms = ('phd', 'doctorate', 'master', 'msc', 'mba', 'bachelor', 'bsc', 'degree', 'diploma')
    ranked = []

    for candidate in candidates:
        resume_text = candidate.get('resume_text', '') or ''
        resume_terms = set(re.findall(r'[a-zA-Z][a-zA-Z+#.-]{2,}', resume_text.lower()))
        matched = sorted(job_terms & resume_terms)
        missing = sorted(job_terms - resume_terms)
        years = re.findall(r'(?:\b|about\s)(\d{1,2})\+?\s+years?', resume_text.lower())
        experience_years = max((int(value) for value in years), default=0)
        role_lines = [line.strip() for line in resume_text.splitlines() if re.search(r'\b(engineer|developer|manager|analyst|designer|specialist|consultant|lead)\b', line, re.I)]
        education = [term.title() for term in education_terms if term in resume_text.lower()]
        raw_score = float(candidate.get('score', 0) or 0)
        if raw_score <= 1:
            score_percent = raw_score * 100
        elif raw_score <= 10:
            score_percent = raw_score * 10
        else:
            score_percent = raw_score
        if not score_percent and matched:
            score_percent = (len(matched) / max(len(job_terms), 1)) * 100
        ranked.append({
            **candidate,
            'match_score': round(min(100, max(0, score_percent)), 1),
            'matched_skills': matched[:12],
            'missing_skills': missing[:12],
            'experience_years': experience_years,
            'relevant_roles': role_lines[:4],
            'education': education[:4],
            'strengths': [f'Matches {len(matched)} job keywords'] + ([f'{experience_years}+ years of experience'] if experience_years else []),
            'gaps': [f'Missing: {", ".join(missing[:4])}'] if missing else ['No major keyword gaps detected'],
        })

    ranked.sort(key=lambda item: (item['match_score'], len(item['matched_skills'])), reverse=True)
    for index, candidate in enumerate(ranked, start=1):
        candidate['rank'] = index
        candidate['is_top_pick'] = bool(ranked and candidate['match_score'] == ranked[0]['match_score'])
    common_missing = sorted(set.intersection(*(set(item['missing_skills']) for item in ranked))) if ranked else []
    strong_match = bool(ranked and ranked[0]['match_score'] >= 70)
    ranking_summary = ' > '.join(item['name'] for item in ranked) or 'No candidates selected'
    explanation = f'{ranking_summary}. ' + ('The top candidate has the strongest overlap with the job requirements.' if ranked else 'Select at least two applicants to compare.')
    return {'candidates': ranked, 'strong_match': strong_match, 'common_missing': common_missing[:8], 'summary': explanation}

def generate_interview_questions(cv_text, job_description, max_retries=3, question_count=10):
    """
    Generates personalized interview questions based on the candidate's CV and the job description.

    Args:
        cv_text (str): The text from the candidate's CV.
        job_description (str): The text from the job description.
        max_retries (int): The maximum number of retries if the API call fails.

    Returns:
        list: A list of generated interview questions or an error message.
    """
    if not current_app.config.get('API_TOKEN'):
        logging.warning('Interview question generation skipped because API_TOKEN is not configured.')
        return ["Error: Configure API_TOKEN to generate interview questions."]
    prompt = f"""Below is an instruction that describes a task, paired with an input that provides further context. Write a response that appropriately completes the request.

### Instruction:
Generate {question_count} personalized interview questions based on the candidate's experience and the job description provided. Don't add anything else, just give the questions and don't repeat questions.

### Input:
Candidate's Resume:
{cv_text}

Job Description:
{job_description}

### Response:
"""
    data = {
        "inputs": prompt,
        "parameters": {
            "max_new_tokens": 1000,
            "temperature": 0.6,
            "top_p": 0.9,
            "do_sample": True
        }
    }

    headers = {
        "Authorization": f"Bearer {current_app.config['API_TOKEN']}",
        "Content-Type": "application/json"
    }

    attempts = max(1, min(int(max_retries), 3))
    for attempt in range(attempts):
        try:
            response = requests.post(
                current_app.config['API_URL'],
                headers=headers,
                json=data,
                timeout=(5, 25),
            )
            response.raise_for_status()
            generated_text = _generated_text(response.json())
            questions = [line.strip() for line in generated_text.split("\n") if line.strip().endswith('?')]
            if len(questions) >= question_count:
                return questions[:question_count]
            logging.warning('AI returned fewer interview questions than requested.')
            break
        except requests.RequestException as error:
            _ai_request_log('Interview question generation request failed.', error)
            status_code = getattr(getattr(error, 'response', None), 'status_code', None)
            if status_code and status_code not in {429, 500, 502, 503, 504}:
                break
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt, 4))
        except (ValueError, TypeError, KeyError, IndexError) as error:
            _ai_request_log('Interview question generation response was invalid.', error)
            break

    return ["AI interview question generation is unavailable; configure API_TOKEN or try again later."]


def generate_interview_followup(question, answer, job_description, max_retries=1):
    """Generate one job-grounded follow-up question; return None if the AI service fails."""
    if not current_app.config.get('API_TOKEN'):
        logging.warning('Interview follow-up generation skipped because API_TOKEN is not configured.')
        return None
    prompt = f"""You are a fair, professional interviewer. Based on the interview question and candidate response, write exactly one concise follow-up question that probes a specific claim, decision, or missing detail. Keep it relevant to the job. Do not evaluate the candidate or include commentary.

Job description:
{job_description[:3000]}

Question:
{question[:1000]}

Candidate response:
{answer[:3000]}

Follow-up question:"""
    headers = {
        "Authorization": f"Bearer {current_app.config.get('API_TOKEN', '')}",
        "Content-Type": "application/json",
    }
    data = {"inputs": prompt, "parameters": {"max_new_tokens": 100, "temperature": 0.4, "do_sample": False}}
    for attempt in range(max_retries):
        try:
            response = requests.post(
                current_app.config['API_URL'], headers=headers, json=data, timeout=20
            )
            response.raise_for_status()
            generated_text = _generated_text(response.json())
            followup = generated_text.split('Follow-up question:')[-1].strip().splitlines()[0].strip(' "')
            if followup.endswith('?') and len(followup) <= 500:
                return followup
        except (requests.RequestException, ValueError, TypeError, KeyError, IndexError) as exc:
            _ai_request_log('Could not generate interview follow-up.', exc)
    return None


def evaluate_interview_transcript(transcript, job_description, criteria=''):
    """Evaluate interview evidence with the configured model and disclose fallback scoring."""
    if not current_app.config.get('API_TOKEN'):
        logging.warning('Transcript evaluation skipped because API_TOKEN is not configured.')
        return None
    prompt = f"""Evaluate this interview transcript only against the job requirements. Do not infer protected traits or use confidence as a personality judgment; score confidence only as clarity and ownership evidenced in the answers. Return a JSON object with integer scores from 0 to 100 for overall_score, technical_knowledge, communication, problem_solving, confidence, and job_compatibility; arrays of up to 4 short strings for strengths and weaknesses; a concise summary; and recommendation exactly one of Strongly Recommended, Recommended, or Not Recommended.

Evaluation criteria:
{criteria[:1500] or 'Assess role-relevant evidence, accuracy, clarity, reasoning, and job requirement alignment equally.'}

Job description:
{job_description[:4000]}

Transcript:
{transcript[:10000]}
"""
    headers = {
        "Authorization": f"Bearer {current_app.config.get('API_TOKEN', '')}",
        "Content-Type": "application/json",
    }
    data = {"inputs": prompt, "parameters": {"max_new_tokens": 700, "temperature": 0.2, "do_sample": False}}
    try:
        response = requests.post(
            current_app.config['API_URL'], headers=headers, json=data, timeout=30
        )
        response.raise_for_status()
        generated_text = _generated_text(response.json())
        start, end = generated_text.find('{'), generated_text.rfind('}')
        if start < 0 or end < start:
            raise ValueError('AI evaluation did not return JSON.')
        report = json.loads(generated_text[start:end + 1])
        score_fields = (
            'overall_score', 'technical_knowledge', 'communication',
            'problem_solving', 'confidence', 'job_compatibility',
        )
        for field in score_fields:
            report[field] = max(0, min(100, int(float(report[field]))))
        report['strengths'] = [str(item)[:300] for item in report.get('strengths', [])[:4]]
        report['weaknesses'] = [str(item)[:300] for item in report.get('weaknesses', [])[:4]]
        report['summary'] = str(report.get('summary', ''))[:2000]
        if report.get('recommendation') not in {
            'Strongly Recommended', 'Recommended', 'Not Recommended'
        }:
            raise ValueError('AI evaluation returned an invalid recommendation.')
        report['source'] = 'AI'
        return report
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
        _ai_request_log('AI transcript evaluation unavailable.', exc)
        return None


def analyze_feedback_sentiment(category, subject, details):
    """Classify opted-in feedback without including account or application identifiers."""
    if not current_app.config.get('API_TOKEN'):
        logging.info('Feedback sentiment analysis skipped because API_TOKEN is not configured.')
        return None
    prompt = f"""Classify the sentiment of the following student feedback as exactly one of positive, neutral, or negative. Judge the tone and satisfaction expressed, not the student's identity or protected traits. Return only a JSON object with one field named sentiment whose value is positive, neutral, or negative.

Category: {category[:80]}
Subject: {subject[:160]}
Feedback: {details[:5000]}
"""
    headers = {
        'Authorization': f"Bearer {current_app.config.get('API_TOKEN', '')}",
        'Content-Type': 'application/json',
    }
    data = {'inputs': prompt, 'parameters': {'max_new_tokens': 40, 'temperature': 0, 'do_sample': False}}
    try:
        response = requests.post(
            current_app.config['API_URL'], headers=headers, json=data, timeout=20
        )
        response.raise_for_status()
        generated_text = _generated_text(response.json())
        start, end = generated_text.find('{'), generated_text.rfind('}')
        if start < 0 or end < start:
            raise ValueError('Sentiment analysis did not return JSON.')
        sentiment = json.loads(generated_text[start:end + 1]).get('sentiment')
        if sentiment not in {'positive', 'neutral', 'negative'}:
            raise ValueError('Sentiment analysis returned an invalid label.')
        return sentiment
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, json.JSONDecodeError) as exc:
        _ai_request_log('Feedback sentiment analysis unavailable.', exc)
        return None


def generate_feedback(question_text, response_text, job_description, max_retries=3):
    """
    Generates feedback based on the candidate's response to an interview question, the question itself, and the job description, and generates a score out of 10 at the end.

    Args:
        question_text (str): The interview question asked to the candidate.
        response_text (str): The candidate's response to the interview question.
        job_description (str): The text from the job description.
        max_retries (int): The maximum number of retries if the API call fails.

    Returns:
        str: The generated feedback or an error message.
    """
    if not current_app.config.get('API_TOKEN'):
        logging.info('Interview feedback generation skipped because API_TOKEN is not configured.')
        return 'AI feedback is unavailable; no automated evaluation was generated.'

    prompt = f"""Below is an interview question, the candidate's response, and the job description. Provide concise , short and constructive feedback on the candidate's response, considering the job requirements and the context of the question. Make sure to include a score out of 10 at the end of the feedback. The score should always be formatted as 'Score: X/10'.

    ### Example:
    Feedback: The candidate provided a well-thought-out response, addressing the key requirements of the job description effectively. However, they could improve on their technical knowledge. Score: 7/10

    ### Interview Question:
    {question_text}

    ### Candidate's Response:
    {response_text}

    ### Job Description:
    {job_description}

    ### Feedback:
    """

    data = {
        "inputs": prompt,
        "parameters": {
            "max_new_tokens": 500,
            "temperature": 0.6,
            "top_p": 0.9,
            "do_sample": True
        }
    }

    headers = {
        "Authorization": f"Bearer {current_app.config['API_TOKEN']}",
        "Content-Type": "application/json"
    }

    attempts = max(1, min(int(max_retries), 3))
    for attempt in range(attempts):
        try:
            response = requests.post(
                current_app.config['API_URL'],
                headers=headers,
                json=data,
                timeout=(5, 25),
            )
            response.raise_for_status()
            generated_text = _generated_text(response.json())
            marker = '### Feedback:'
            feedback = generated_text.split(marker, 1)[-1].strip()
            if not feedback:
                raise ValueError('AI provider returned empty feedback.')
            return feedback
        except requests.RequestException as error:
            _ai_request_log('Interview feedback generation request failed.', error)
            status_code = getattr(getattr(error, 'response', None), 'status_code', None)
            if status_code and status_code not in {429, 500, 502, 503, 504}:
                break
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt, 4))
        except (ValueError, TypeError, KeyError, IndexError) as error:
            _ai_request_log('Interview feedback generation response was invalid.', error)
            break

    return 'AI feedback is unavailable; no automated evaluation was generated.'


def evaluate_interview_response(question_text, response_text, job_description, resume_text='', max_retries=3):
    """Return a real AI evaluation or an explicit unavailable result."""
    unavailable = {
        'score': None,
        'feedback': 'AI evaluation is unavailable; manual review is required.',
        'source': 'unavailable',
    }
    if not current_app.config.get('API_TOKEN'):
        logging.info('Interview response evaluation skipped because API_TOKEN is not configured.')
        return unavailable

    prompt = f"""Assess the candidate's answer for relevance to the role, technical depth, clarity, and alignment to the job description. Provide concise feedback and a score out of 10 formatted exactly as 'Score: X/10'.

Question: {question_text}
Candidate answer: {response_text}
Job description: {job_description}
Resume highlights: {resume_text[:1500]}
"""
    data = {
        "inputs": prompt,
        "parameters": {
            "max_new_tokens": 400,
            "temperature": 0.5,
            "top_p": 0.9,
            "do_sample": True,
        },
    }
    headers = {
        "Authorization": f"Bearer {current_app.config['API_TOKEN']}",
        "Content-Type": "application/json",
    }

    attempts = max(1, min(int(max_retries), 3))
    for attempt in range(attempts):
        try:
            response = requests.post(
                current_app.config['API_URL'],
                headers=headers,
                json=data,
                timeout=(5, 30),
            )
            response.raise_for_status()
            generated_text = _generated_text(response.json()).strip()
            score = extract_score(generated_text)
            if score is not None:
                return {'score': round(float(score), 1), 'feedback': generated_text, 'source': 'AI'}
            raise ValueError('AI provider response did not contain a score.')
        except requests.RequestException as error:
            _ai_request_log('Interview response evaluation request failed.', error)
            status_code = getattr(getattr(error, 'response', None), 'status_code', None)
            if status_code and status_code not in {429, 500, 502, 503, 504}:
                break
            if attempt + 1 < attempts:
                time.sleep(min(2 ** attempt, 4))
        except (ValueError, TypeError, KeyError, IndexError) as error:
            _ai_request_log('Interview response evaluation response was invalid.', error)
            break
    return unavailable


def convert_keys_to_strings(data):
    """
    Recursively converts all dictionary keys to strings.

    Args:
        data (dict or list): The input dictionary or list to process.

    Returns:
        dict or list: The processed data with all keys converted to strings.
    """
    if isinstance(data, dict):
        return {str(k): convert_keys_to_strings(v) for k, v in data.items()}
    elif isinstance(data, list):
        return [convert_keys_to_strings(i) for i in data]
    else:
        return data

def extract_score(feedback):
    """
    Extracts the score from the feedback text using multiple patterns.

    Args:
        feedback (str): The feedback text containing the score.

    Returns:
        int: The extracted score or None if no score was found.
    """
    patterns = [
        r'\b(\d{1,2})\s*/\s*10\b',                # Matches "3/10", "3 / 10", etc.
        r'\b(\d{1,2})\s*out\s+of\s+10\b',         # Matches "3 out of 10", etc.
        r'\b(\d{1,2})\s*over\s*10\b',             # Matches "3 over 10", etc.
        r'\bscore\s+is\s+(\d{1,2})\b',            # Matches "score is 10", "score is 3", etc.
        r'\brated\s+(\d{1,2})\s*/\s*10\b',        # Matches "rated 7/10", etc.
        r'\brating\s+of\s+(\d{1,2})\s*/\s*10\b',  # Matches "rating of 8/10", etc.
        r'\bgave\s+it\s+a\s+(\d{1,2})\b',         # Matches "gave it a 5", etc.
        r'\b(\d{1,2})\b\s+(?:points|stars)\s*/\s*10\b' # Matches "5 points / 10", "5 stars / 10", etc.
    ]

    for pattern in patterns:
        match = re.search(pattern, feedback, re.IGNORECASE)
        if match:
            return int(match.group(1))

    logging.warning("No score found in feedback.")
    return None
