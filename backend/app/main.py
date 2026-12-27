
import os
import sqlite3
import asyncio
import random
import json

from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional

import httpx

from fastapi import (
    FastAPI,
    HTTPException,
    Depends,
    WebSocket,
    WebSocketDisconnect,
    Header
)
from fastapi.middleware.cors import CORSMiddleware

from pydantic import BaseModel, EmailStr, Field
from jose import jwt
from passlib.context import CryptContext


# =========================================================
# CONFIGURATION
# =========================================================

BASE = Path(__file__).resolve().parent.parent

DB_PATH = os.getenv(
    'DATABASE_PATH',
    str(BASE / 'krikbuzz.db')
)

SECRET = os.getenv(
    'JWT_SECRET',
    'CHANGE_THIS_SECRET_BEFORE_DEPLOYMENT'
)

ALGORITHM = 'HS256'

GEMINI_API_KEY = os.getenv('GEMINI_API_KEY', '')

GEMINI_MODEL = os.getenv(
    'GEMINI_MODEL',
    'gemini-3.5-flash-lite'
).strip()

if GEMINI_MODEL in ('gemini-2.5-flash', 'gemini-2.0-flash'):
    print(
        f'Gemini model {GEMINI_MODEL} is retired; '
        'using gemini-3.5-flash-lite instead.'
    )
    GEMINI_MODEL = 'gemini-3.5-flash-lite'
AUTO_SIMULATE = os.getenv(
    'AUTO_SIMULATE',
    'true'
).lower() == 'true'

MAX_OVERS = 20
BALL_INTERVAL = 3

pwd = CryptContext(
    schemes=['bcrypt'],
    deprecated='auto'
)


app = FastAPI(
    title='Krikbuzz Live API',
    version='1.0.0'
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=os.getenv(
        'CORS_ORIGINS',
        'http://localhost:5173'
    ).split(','),
    allow_credentials=True,
    allow_methods=['*'],
    allow_headers=['*']
)


# =========================================================
# WEBSOCKET HUB
# =========================================================

class Hub:

    def __init__(self):
        self.rooms = {}

    async def connect(self, match_id, ws):
        await ws.accept()

        self.rooms.setdefault(
            match_id,
            set()
        ).add(ws)

    def disconnect(self, match_id, ws):
        self.rooms.get(
            match_id,
            set()
        ).discard(ws)

    async def broadcast(self, match_id, payload):

        dead = []

        for ws in list(
            self.rooms.get(match_id, set())
        ):

            try:
                await ws.send_json(payload)

            except Exception:
                dead.append(ws)

        for ws in dead:
            self.disconnect(match_id, ws)


hub = Hub()

simulator_task = None


# =========================================================
# DATABASE
# =========================================================

def db():

    con = sqlite3.connect(
        DB_PATH,
        check_same_thread=False
    )

    con.row_factory = sqlite3.Row

    return con


def now():

    return datetime.now(
        timezone.utc
    ).isoformat()


def rowdict(row):

    return dict(row) if row else None


def init_db():

    con = db()

    cur = con.cursor()

    cur.executescript(
        '''
        PRAGMA journal_mode=WAL;

        CREATE TABLE IF NOT EXISTS users(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            email TEXT UNIQUE NOT NULL,
            password_hash TEXT NOT NULL,
            name TEXT NOT NULL,
            role TEXT NOT NULL DEFAULT 'fan',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS matches(
            id TEXT PRIMARY KEY,
            title TEXT NOT NULL,
            team_a TEXT NOT NULL,
            team_b TEXT NOT NULL,
            status TEXT NOT NULL DEFAULT 'live',
            created_at TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS balls(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            match_id TEXT NOT NULL,
            seq INTEGER NOT NULL,
            innings INTEGER NOT NULL,
            over_no INTEGER NOT NULL,
            ball_no INTEGER NOT NULL,
            runs INTEGER NOT NULL,
            extras INTEGER NOT NULL DEFAULT 0,
            wicket INTEGER NOT NULL DEFAULT 0,
            legal INTEGER NOT NULL DEFAULT 1,
            batter TEXT NOT NULL,
            bowler TEXT NOT NULL,
            commentary TEXT,
            created_at TEXT NOT NULL,
            UNIQUE(match_id, seq)
        );

        CREATE TABLE IF NOT EXISTS predictions(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            match_id TEXT NOT NULL,
            innings INTEGER NOT NULL,
            over_no INTEGER NOT NULL,
            bucket TEXT NOT NULL,
            points INTEGER NOT NULL DEFAULT 0,
            scored INTEGER NOT NULL DEFAULT 0,
            created_at TEXT NOT NULL,
            UNIQUE(user_id, match_id, innings, over_no)
        );

        CREATE TABLE IF NOT EXISTS chat(
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            user_id INTEGER NOT NULL,
            match_id TEXT NOT NULL,
            text TEXT NOT NULL,
            created_at TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_balls_match_seq
        ON balls(match_id, seq);

        CREATE INDEX IF NOT EXISTS idx_predictions_match
        ON predictions(match_id, innings, over_no);
        '''
    )

    cur.execute(
        '''
        INSERT OR IGNORE INTO matches(
            id, title, team_a, team_b, status, created_at
        )
        VALUES(?, ?, ?, ?, ?, ?)
        ''',
        (
            'demo',
            'India vs Australia - Live Demo',
            'India',
            'Australia',
            'live',
            now()
        )
    )

    con.commit()

    con.close()


# =========================================================
# AUTHENTICATION
# =========================================================

def token_for(user):

    return jwt.encode(
        {
            'sub': str(user['id']),
            'role': user['role'],
            'exp': datetime.now(timezone.utc)
            + timedelta(days=7)
        },
        SECRET,
        algorithm=ALGORITHM
    )


def user_from_token(token):

    try:

        data = jwt.decode(
            token,
            SECRET,
            algorithms=[ALGORITHM]
        )

        con = db()

        user = con.execute(
            '''
            SELECT id, email, name, role
            FROM users
            WHERE id=?
            ''',
            (int(data['sub']),)
        ).fetchone()

        con.close()

        return rowdict(user)

    except Exception:

        return None


async def current_user(
    authorization: Optional[str] = Header(None)
):

    if (
        not authorization
        or not authorization.lower().startswith('bearer ')
    ):

        raise HTTPException(
            401,
            'Bearer token required'
        )

    token = authorization.split(' ', 1)[1]

    user = user_from_token(token)

    if not user:

        raise HTTPException(
            401,
            'Invalid or expired token'
        )

    return user


async def admin_user(
    user=Depends(current_user)
):

    if user['role'] != 'admin':

        raise HTTPException(
            403,
            'Admin role required'
        )

    return user


# =========================================================
# REQUEST SCHEMAS
# =========================================================

class Signup(BaseModel):

    email: EmailStr

    password: str = Field(
        min_length=8
    )

    name: str = Field(
        min_length=2,
        max_length=60
    )


class Login(BaseModel):

    email: EmailStr

    password: str


class PredictionIn(BaseModel):

    innings: int = Field(
        ge=1,
        le=2
    )

    over: int = Field(
        ge=1,
        le=50
    )

    bucket: str


class ChatIn(BaseModel):

    text: str = Field(
        min_length=1,
        max_length=500
    )


class AskIn(BaseModel):

    question: str = Field(
        min_length=3,
        max_length=500
    )


# =========================================================
# STARTUP / SHUTDOWN
# =========================================================

@app.on_event('startup')
async def startup():

    global simulator_task

    init_db()

    if not AUTO_SIMULATE:
        print('Auto simulator disabled.')
        return

    con = db()

    match = con.execute(
        '''
        SELECT status
        FROM matches
        WHERE id='demo'
        '''
    ).fetchone()

    legal = con.execute(
        '''
        SELECT COUNT(*) n
        FROM balls
        WHERE match_id='demo'
        AND innings=1
        AND legal=1
        '''
    ).fetchone()['n']

    con.close()

    if not match:

        print('Demo match not found.')
        return

    if match['status'] != 'live':

        print('Demo match is not live. Simulator not started.')
        return

    if legal >= MAX_OVERS * 6:

        print('Demo match already completed.')
        return

    simulator_task = asyncio.create_task(
        simulator()
    )

    print('Demo simulator started.')


@app.on_event('shutdown')
async def shutdown():

    global simulator_task

    if simulator_task:

        simulator_task.cancel()

        try:
            await simulator_task

        except asyncio.CancelledError:
            pass


# =========================================================
# HEALTH
# =========================================================

@app.get('/api/health')
def health():

    return {
        'status': 'ok'
    }


# =========================================================
# SIGNUP
# =========================================================

@app.post('/api/auth/signup')
def signup(body: Signup):

    con = db()

    try:

        cur = con.execute(
            '''
            INSERT INTO users(
                email,
                password_hash,
                name,
                role,
                created_at
            )
            VALUES(?,?,?,?,?)
            ''',
            (
                body.email.lower(),
                pwd.hash(body.password),
                body.name,
                'fan',
                now()
            )
        )

        con.commit()

        user = {
            'id': cur.lastrowid,
            'email': body.email.lower(),
            'name': body.name,
            'role': 'fan'
        }

        return {
            'token': token_for(user),
            'user': user
        }

    except sqlite3.IntegrityError:

        raise HTTPException(
            409,
            'Email already registered'
        )

    finally:

        con.close()


# =========================================================
# LOGIN
# =========================================================

@app.post('/api/auth/login')
def login(body: Login):

    con = db()

    user_row = con.execute(
        '''
        SELECT *
        FROM users
        WHERE email=?
        ''',
        (body.email.lower(),)
    ).fetchone()

    con.close()

    if (
        not user_row
        or not pwd.verify(
            body.password,
            user_row['password_hash']
        )
    ):

        raise HTTPException(
            401,
            'Invalid email or password'
        )

    user = {
        'id': user_row['id'],
        'email': user_row['email'],
        'name': user_row['name'],
        'role': user_row['role']
    }

    return {
        'token': token_for(user),
        'user': user
    }


@app.get('/api/auth/me')
def me(user=Depends(current_user)):

    return {
        'user': user
    }


# =========================================================
# MATCHES
# =========================================================

@app.get('/api/matches')
def matches():

    con = db()

    rows = con.execute(
        '''
        SELECT *
        FROM matches
        ORDER BY created_at DESC
        '''
    ).fetchall()

    con.close()

    return {
        'matches': [
            rowdict(row)
            for row in rows
        ]
    }


# =========================================================
# SCORE STATE
# =========================================================

def score_state(match_id):

    con = db()

    rows = con.execute(
        '''
        SELECT *
        FROM balls
        WHERE match_id=?
        ORDER BY seq
        ''',
        (match_id,)
    ).fetchall()

    con.close()

    total = sum(
        row['runs'] + row['extras']
        for row in rows
    )

    wickets = sum(
        row['wicket']
        for row in rows
    )

    legal = sum(
        row['legal']
        for row in rows
    )

    overs = f'{legal // 6}.{legal % 6}'

    run_rate = (
        round(total / (legal / 6), 2)
        if legal
        else 0
    )

    return {
        'runs': total,
        'wickets': wickets,
        'overs': overs,
        'runRate': run_rate,
        'legalBalls': legal,
        'balls': rows
    }


@app.get('/api/matches/{match_id}/score')
def score(match_id: str):

    state = score_state(match_id)

    return {
        key: value
        for key, value in state.items()
        if key != 'balls'
    }


@app.get('/api/matches/{match_id}/balls')
def get_balls(
    match_id: str,
    since: int = 0
):

    con = db()

    rows = con.execute(
        '''
        SELECT *
        FROM balls
        WHERE match_id=?
        AND seq>?
        ORDER BY seq
        ''',
        (match_id, since)
    ).fetchall()

    con.close()

    return {
        'balls': [
            rowdict(row)
            for row in rows
        ]
    }


# =========================================================
# AI HELPER
# =========================================================

async def ai_text(prompt, fallback):
    if not GEMINI_API_KEY:
        print("AI ERROR: GEMINI_API_KEY is missing")
        return fallback

    try:
        async with httpx.AsyncClient(timeout=30) as client:
            url = (
                "https://generativelanguage.googleapis.com/"
                f"v1beta/models/{GEMINI_MODEL}:generateContent"
            )

            response = await client.post(
                url,
                headers={
                    "x-goog-api-key": GEMINI_API_KEY
                },
                json={
                    "contents": [
                        {
                            "parts": [
                                {"text": prompt}
                            ]
                        }
                    ],
                    "generationConfig": {
                        "temperature": 0.3,
                        "maxOutputTokens": 250
                    }
                }
            )

            if response.status_code != 200:
                print("Gemini HTTP Status:", response.status_code)
                print("Gemini Response:", response.text[:2000])
                return fallback

            data = response.json()
            candidates = data.get("candidates", [])

            if not candidates:
                print("Gemini returned no candidates:", data)
                return fallback

            parts = candidates[0].get("content", {}).get("parts", [])

            answer = " ".join(
                part.get("text", "")
                for part in parts
            ).strip()

            if not answer:
                print("Gemini returned empty answer:", data)
                return fallback

            return answer

    except Exception as error:
        print("AI ERROR TYPE:", type(error).__name__)
        print("AI ERROR DETAILS:", repr(error))
        return fallback

# =========================================================
# BALL COMMENTARY
# =========================================================

def ball_commentary(ball):

    if ball['wicket']:

        return (
            f"WICKET! {ball['batter']} is dismissed. "
            "A huge moment in the match."
        )

    total = ball['runs'] + ball['extras']

    if total == 4:

        return (
            f"FOUR! {ball['batter']} finds "
            "the boundary with a crisp stroke."
        )

    if total == 6:

        return (
            f"SIX! {ball['batter']} launches it "
            "over the ropes. What a hit!"
        )

    return (
        f"{ball['batter']} collects {total} run(s). "
        f"{ball['bowler']} keeps the contest moving."
    )


# =========================================================
# ADD BALL
# =========================================================

async def add_ball(match_id='demo'):

    con = db()

    match = con.execute(
        '''
        SELECT status
        FROM matches
        WHERE id=?
        ''',
        (match_id,)
    ).fetchone()

    if not match:

        con.close()

        raise HTTPException(
            404,
            'Match not found'
        )

    if match['status'] != 'live':

        con.close()

        return None

    last = con.execute(
        '''
        SELECT *
        FROM balls
        WHERE match_id=?
        ORDER BY seq DESC
        LIMIT 1
        ''',
        (match_id,)
    ).fetchone()

    seq = (
        last['seq'] + 1
        if last
        else 1
    )

    legal_count = con.execute(
        '''
        SELECT COUNT(*) n
        FROM balls
        WHERE match_id=?
        AND innings=1
        AND legal=1
        ''',
        (match_id,)
    ).fetchone()['n']

    # Maximum 20 overs
    if legal_count >= MAX_OVERS * 6:

        con.execute(
            '''
            UPDATE matches
            SET status='completed'
            WHERE id=?
            ''',
            (match_id,)
        )

        con.commit()
        con.close()

        return None

    innings = 1

    over_no = legal_count // 6 + 1

    ball_no = legal_count % 6 + 1

    runs = random.choices(
        [0, 1, 2, 3, 4, 6],
        [28, 34, 12, 3, 16, 7]
    )[0]

    wicket = (
        1
        if random.random() < 0.045
        else 0
    )

    legal = 1

    batter = random.choice([
        'R. Sharma',
        'V. Kohli',
        'S. Gill',
        'H. Pandya',
        'S. Iyer'
    ])

    bowler = random.choice([
        'P. Cummins',
        'M. Starc',
        'J. Hazlewood',
        'A. Zampa'
    ])

    ball = {
        'match_id': match_id,
        'seq': seq,
        'innings': innings,
        'over_no': over_no,
        'ball_no': ball_no,
        'runs': runs,
        'extras': 0,
        'wicket': wicket,
        'legal': legal,
        'batter': batter,
        'bowler': bowler
    }

    fallback = ball_commentary(ball)

    cur = con.execute(
        '''
        INSERT INTO balls(
            match_id,
            seq,
            innings,
            over_no,
            ball_no,
            runs,
            extras,
            wicket,
            legal,
            batter,
            bowler,
            commentary,
            created_at
        )
        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)
        ''',
        (
            match_id,
            seq,
            innings,
            over_no,
            ball_no,
            runs,
            0,
            wicket,
            legal,
            batter,
            bowler,
            '',
            now()
        )
    )

    ball['id'] = cur.lastrowid

    ball['commentary'] = fallback

    # Mark match completed on the final ball
    if legal_count + 1 >= MAX_OVERS * 6:

        con.execute(
            '''
            UPDATE matches
            SET status='completed'
            WHERE id=?
            ''',
            (match_id,)
        )

    con.commit()

    con.close()

    # Broadcast immediately after persistence
    await hub.broadcast(
        match_id,
        {
            'type': 'ball',
            'seq': seq,
            'ball': ball
        }
    )

    # AI commentary runs separately
    asyncio.create_task(
        update_commentary(ball)
    )

    # Score prediction after every completed over
    if ball_no == 6:

        score_predictions(
            match_id,
            innings,
            over_no
        )

    return ball


# =========================================================
# AI COMMENTARY UPDATE
# =========================================================

async def update_commentary(ball):

    prompt = (
        'Write one short factual cricket commentary line '
        'using only these facts: '
        f"batter {ball['batter']}, "
        f"bowler {ball['bowler']}, "
        f"runs {ball['runs']}, "
        f"wicket {ball['wicket']}. "
        'Do not add other statistics.'
    )

    commentary = await ai_text(
        prompt,
        ball_commentary(ball)
    )

    con = db()

    con.execute(
        '''
        UPDATE balls
        SET commentary=?
        WHERE match_id=?
        AND seq=?
        ''',
        (
            commentary,
            ball['match_id'],
            ball['seq']
        )
    )

    con.commit()

    con.close()

    await hub.broadcast(
        ball['match_id'],
        {
            'type': 'commentary',
            'seq': ball['seq'],
            'commentary': commentary
        }
    )


# =========================================================
# AUTOMATIC SIMULATOR
# =========================================================

async def simulator():

    while True:

        try:

            ball = await add_ball('demo')

            if ball is None:

                print(
                    'Demo match completed. '
                    'Simulator stopped.'
                )

                break

            if (
                ball['over_no'] == MAX_OVERS
                and ball['ball_no'] == 6
            ):

                print(
                    'Demo match completed: '
                    f'{MAX_OVERS} overs.'
                )

                break

        except asyncio.CancelledError:

            raise

        except Exception as error:

            print(
                'Simulator error:',
                error
            )

        await asyncio.sleep(BALL_INTERVAL)


# =========================================================
# MANUAL SIMULATION - ADMIN ONLY
# =========================================================

@app.post('/api/matches/{match_id}/simulate')
async def simulate(
    match_id: str,
    user=Depends(admin_user)
):

    ball = await add_ball(match_id)

    if ball is None:

        raise HTTPException(
            409,
            'Match is already completed.'
        )

    return {
        'ball': ball
    }


# =========================================================
# WEBSOCKET
# =========================================================

@app.websocket('/ws')
async def websocket_endpoint(
    ws: WebSocket,
    matchId: str = 'demo',
    since: int = 0
):

    await hub.connect(
        matchId,
        ws
    )

    try:

        con = db()

        rows = con.execute(
            '''
            SELECT *
            FROM balls
            WHERE match_id=?
            AND seq>?
            ORDER BY seq
            ''',
            (
                matchId,
                since
            )
        ).fetchall()

        con.close()

        for row in rows:

            await ws.send_json(
                {
                    'type': 'ball',
                    'seq': row['seq'],
                    'ball': rowdict(row)
                }
            )

        while True:

            await ws.receive_text()

    except WebSocketDisconnect:

        pass

    finally:

        hub.disconnect(
            matchId,
            ws
        )


# =========================================================
# PREDICTIONS
# =========================================================

@app.post('/api/matches/{match_id}/predictions')
def predict(
    match_id: str,
    body: PredictionIn,
    user=Depends(current_user)
):

    if body.bucket not in [
        '0-5',
        '6-10',
        '11+'
    ]:

        raise HTTPException(
            422,
            'bucket must be 0-5, 6-10 or 11+'
        )

    con = db()

    match = con.execute(
        '''
        SELECT status
        FROM matches
        WHERE id=?
        ''',
        (match_id,)
    ).fetchone()

    if not match:

        con.close()

        raise HTTPException(
            404,
            'Match not found'
        )

    if match['status'] != 'live':

        con.close()

        raise HTTPException(
            409,
            'Match is not live. Predictions are closed.'
        )

    legal = con.execute(
        '''
        SELECT COUNT(*) n
        FROM balls
        WHERE match_id=?
        AND innings=?
        AND legal=1
        ''',
        (
            match_id,
            body.innings
        )
    ).fetchone()['n']

    current_over = legal // 6 + 1

    open_over = (
        current_over
        if legal % 6 == 0
        else current_over + 1
    )

    if body.over != open_over:

        con.close()

        raise HTTPException(
            409,
            'Prediction is locked once the over starts '
            'or the requested over is not next.'
        )

    try:

        con.execute(
            '''
            INSERT INTO predictions(
                user_id,
                match_id,
                innings,
                over_no,
                bucket,
                created_at
            )
            VALUES(?,?,?,?,?,?)
            ''',
            (
                user['id'],
                match_id,
                body.innings,
                body.over,
                body.bucket,
                now()
            )
        )

        con.commit()

    except sqlite3.IntegrityError:

        con.close()

        raise HTTPException(
            409,
            'One prediction per fan per over'
        )

    con.close()

    return {
        'status': 'submitted',
        'innings': body.innings,
        'over': body.over,
        'bucket': body.bucket
    }


# =========================================================
# SCORE PREDICTIONS
# =========================================================

def score_predictions(
    match_id,
    innings,
    over_no
):

    con = db()

    predictions = con.execute(
        '''
        SELECT id, bucket
        FROM predictions
        WHERE match_id=?
        AND innings=?
        AND over_no=?
        AND scored=0
        ''',
        (
            match_id,
            innings,
            over_no
        )
    ).fetchall()

    balls = con.execute(
        '''
        SELECT runs, extras
        FROM balls
        WHERE match_id=?
        AND innings=?
        AND over_no=?
        ''',
        (
            match_id,
            innings,
            over_no
        )
    ).fetchall()

    total = sum(
        ball['runs'] + ball['extras']
        for ball in balls
    )

    actual = (
        '0-5'
        if total <= 5
        else (
            '6-10'
            if total <= 10
            else '11+'
        )
    )

    order = [
        '0-5',
        '6-10',
        '11+'
    ]

    for prediction in predictions:

        if prediction['bucket'] == actual:

            points = 10

        elif (
            abs(
                order.index(prediction['bucket'])
                - order.index(actual)
            ) == 1
        ):

            points = 3

        else:

            points = 0

        con.execute(
            '''
            UPDATE predictions
            SET points=?,
                scored=1
            WHERE id=?
            ''',
            (
                points,
                prediction['id']
            )
        )

    con.commit()

    con.close()


# =========================================================
# LEADERBOARD
# =========================================================

@app.get('/api/matches/{match_id}/leaderboard')
def leaderboard(match_id: str):

    con = db()

    rows = con.execute(
        '''
        SELECT
            u.id,
            u.name,
            COALESCE(SUM(p.points), 0) points,
            COUNT(p.id) predictions
        FROM users u
        LEFT JOIN predictions p
            ON p.user_id=u.id
            AND p.match_id=?
        GROUP BY u.id
        ORDER BY points DESC, u.name
        LIMIT 100
        ''',
        (match_id,)
    ).fetchall()

    con.close()

    return {
        'leaderboard': [
            rowdict(row)
            for row in rows
        ]
    }


# =========================================================
# CHAT MODERATION
# =========================================================

BAD_WORDS = {
    'idiot',
    'stupid',
    'moron',
    'fuck',
    'shit',
    'bastard'
}


# =========================================================
# SEND CHAT
# =========================================================

@app.post('/api/matches/{match_id}/chat')
async def send_chat(
    match_id: str,
    body: ChatIn,
    user=Depends(current_user)
):

    message_text = body.text.strip()

    if not message_text:

        raise HTTPException(
            422,
            'Message cannot be empty'
        )

    con = db()

    ten_seconds_ago = (
        datetime.now(timezone.utc)
        - timedelta(seconds=10)
    ).isoformat()

    count = con.execute(
        '''
        SELECT COUNT(*) n
        FROM chat
        WHERE user_id=?
        AND created_at>?
        ''',
        (
            user['id'],
            ten_seconds_ago
        )
    ).fetchone()['n']

    if count >= 5:

        con.close()

        raise HTTPException(
            429,
            'Rate limit: maximum 5 messages per 10 seconds'
        )

    flagged = any(
        word in message_text.lower().split()
        for word in BAD_WORDS
    )

    if GEMINI_API_KEY:

        verdict = await ai_text(
            (
                'Moderate this user chat message. '
                'Reply only BLOCK or ALLOW. '
                'Block harassment, hate, threats, explicit abuse. '
                f'Message: {message_text}'
            ),
            'ALLOW'
        )

        flagged = (
            flagged
            or 'BLOCK' in verdict.upper()
        )

    if flagged:

        con.close()

        raise HTTPException(
            422,
            'Message blocked by AI moderation'
        )

    created_at = now()

    cur = con.execute(
        '''
        INSERT INTO chat(
            user_id,
            match_id,
            text,
            created_at
        )
        VALUES(?,?,?,?)
        ''',
        (
            user['id'],
            match_id,
            message_text,
            created_at
        )
    )

    con.commit()

    item = {
        'id': cur.lastrowid,
        'user_id': user['id'],
        'name': user['name'],
        'text': message_text,
        'created_at': created_at
    }

    con.close()

    await hub.broadcast(
        match_id,
        {
            'type': 'chat',
            'message': item
        }
    )

    return {
        'message': item
    }


# =========================================================
# CHAT HISTORY
# =========================================================

@app.get('/api/matches/{match_id}/chat')
def chat_history(
    match_id: str,
    limit: int = 50
):

    con = db()

    rows = con.execute(
        '''
        SELECT
            c.id,
            c.user_id,
            u.name,
            c.text,
            c.created_at
        FROM chat c
        JOIN users u
            ON u.id=c.user_id
        WHERE c.match_id=?
        ORDER BY c.id DESC
        LIMIT ?
        ''',
        (
            match_id,
            min(limit, 100)
        )
    ).fetchall()

    con.close()

    return {
        'messages': [
            rowdict(row)
            for row in reversed(rows)
        ]
    }


#
# =========================================================
# ASK MATCH - DATA GROUNDED AI
# =========================================================

@app.post('/api/matches/{match_id}/ask')
async def ask(
    match_id: str,
    body: AskIn,
    user=Depends(current_user)
):
    con = db()

    try:
        match = con.execute(
            '''
            SELECT id, title, team_a, team_b, status
            FROM matches
            WHERE id=?
            ''',
            (match_id,)
        ).fetchone()

        if not match:
            raise HTTPException(404, 'Match not found')

        balls = con.execute(
            '''
            SELECT
                batter,
                bowler,
                runs,
                extras,
                wicket,
                legal,
                over_no,
                ball_no
            FROM balls
            WHERE match_id=?
            ORDER BY seq
            ''',
            (match_id,)
        ).fetchall()

    finally:
        con.close()

    if not balls:
        return {
            'answer': 'There is no recorded ball data yet. Please try again after the match starts.',
            'mode': 'fallback'
        }

    # Match totals
    total_runs = sum(
        ball['runs'] + ball['extras']
        for ball in balls
    )

    wickets = sum(
        ball['wicket']
        for ball in balls
    )

    legal_balls = sum(
        ball['legal']
        for ball in balls
    )

    overs = f'{legal_balls // 6}.{legal_balls % 6}'

    run_rate = (
        round(total_runs / (legal_balls / 6), 2)
        if legal_balls else 0
    )

    # Batter statistics
    batter_stats = {}

    for ball in balls:
        name = ball['batter']

        if name not in batter_stats:
            batter_stats[name] = {
                'runs': 0,
                'balls_faced': 0,
                'fours': 0,
                'sixes': 0
            }

        batter_stats[name]['runs'] += ball['runs']

        if ball['legal']:
            batter_stats[name]['balls_faced'] += 1

        if ball['runs'] == 4:
            batter_stats[name]['fours'] += 1

        if ball['runs'] == 6:
            batter_stats[name]['sixes'] += 1

    top_scorers = sorted(
        [
            {
                'player': name,
                **stats
            }
            for name, stats in batter_stats.items()
        ],
        key=lambda item: item['runs'],
        reverse=True
    )

    # Over-wise statistics
    over_stats = {}

    for ball in balls:
        over_no = ball['over_no']

        if over_no not in over_stats:
            over_stats[over_no] = {
                'runs': 0,
                'wickets': 0,
                'balls': 0
            }

        over_stats[over_no]['runs'] += (
            ball['runs'] + ball['extras']
        )

        over_stats[over_no]['wickets'] += ball['wicket']
        over_stats[over_no]['balls'] += ball['legal']

    # Recent deliveries
    recent_balls = [
        {
            'over': ball['over_no'],
            'ball': ball['ball_no'],
            'batter': ball['batter'],
            'bowler': ball['bowler'],
            'runs': ball['runs'],
            'extras': ball['extras'],
            'wicket': ball['wicket']
        }
        for ball in balls[-12:]
    ]

    # Actual match data passed to AI
    match_data = {
        'match': {
            'title': match['title'],
            'team_a': match['team_a'],
            'team_b': match['team_b'],
            'status': match['status']
        },
        'score': {
            'total_runs': total_runs,
            'wickets': wickets,
            'overs': overs,
            'legal_balls': legal_balls,
            'run_rate': run_rate
        },
        'top_scorers': top_scorers,
        'over_statistics': over_stats,
        'recent_deliveries': recent_balls,
        'recorded_deliveries': len(balls)
    }

    # No API key: return a clear fallback
    if not GEMINI_API_KEY:
        return {
            'answer': (
                'AI service is not configured. '
                'Please configure GEMINI_API_KEY '
                'to ask natural language match questions.'
            ),
            'mode': 'fallback'
        }

    prompt = f"""
You are Krikbuzz Live's cricket match assistant.

Answer the user's question using ONLY the supplied match data.

Rules:
1. Understand natural language questions.
2. Answer questions about score, players, batting,
   wickets, overs, run rate, over performance,
   recent deliveries and match status.
3. Use actual numbers from the supplied data.
4. Never invent players, statistics or events.
5. If the data does not contain the answer,
   clearly explain what information is unavailable.
6. If the user asks for analysis, provide a short
   explanation based on available statistics.
7. Keep the answer clear, friendly and concise.
8. Do not claim that a player is out unless the
   recorded data supports that statement.

MATCH DATA:
{json.dumps(match_data, ensure_ascii=False)}

USER QUESTION:
{body.question}
"""

    fallback = (
        'Sorry, I could not generate an AI answer right now. '
        'Please try again.'
    )

    answer = await ai_text(prompt, fallback)

    return {
        'answer': answer,
        'mode': 'ai'
    }


# =========================================================
# ADMIN PROMOTION
# =========================================================

@app.post('/api/admin/promote/{email}')
def promote(
    email: str,
    user=Depends(admin_user)
):

    con = db()

    cur = con.execute(
        '''
        UPDATE users
        SET role='admin'
        WHERE email=?
        ''',
        (email.lower(),)
    )

    con.commit()

    con.close()

    if not cur.rowcount:

        raise HTTPException(
            404,
            'User not found'
        )

    return {
        'status': 'updated',
        'email': email,
        'role': 'admin'
    }
