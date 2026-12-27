
import React, { useEffect, useMemo, useRef, useState } from 'react';
import { createRoot } from 'react-dom/client';
import {
  Activity,
  MessageCircle,
  BrainCircuit,
  Trophy,
  Radio,
  Send,
  LogIn,
  LogOut,
  RefreshCw,
  ShieldCheck,
  ChevronRight,
  Target,
  Zap
} from 'lucide-react';

import './style.css';

const API = import.meta.env.VITE_API_URL || 'http://localhost:8000';
const AUTH_EXPIRED_EVENT = 'kb-auth-expired';

// API helper
async function req(path, opts = {}) {
  const token = localStorage.getItem('kb_token');

  const response = await fetch(API + path, {
    ...opts,
    headers: {
      'Content-Type': 'application/json',
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...(opts.headers || {})
    }
  });

  const data = await response.json().catch(() => ({
    detail: 'Invalid server response'
  }));

  if (!response.ok) {
    const detail = data.detail;
    const sessionExpired =
      response.status === 401 &&
      ['Bearer token required', 'Invalid or expired token'].includes(detail);

    if (sessionExpired && localStorage.getItem('kb_token') === token) {
      localStorage.removeItem('kb_token');
      localStorage.removeItem('kb_user');
      window.dispatchEvent(new Event(AUTH_EXPIRED_EVENT));
    }

    const message = Array.isArray(detail)
      ? detail.map(item => item.msg || JSON.stringify(item)).join(', ')
      : typeof detail === 'object' && detail !== null
        ? JSON.stringify(detail)
        : detail || 'Request failed';

    throw new Error(
      sessionExpired
        ? 'Your session expired. Please sign in again.'
        : message
    );
  }

  return data;
}

function App() {
  const [user, setUser] = useState(() =>
    JSON.parse(localStorage.getItem('kb_user') || 'null')
  );
  const [match, setMatch] = useState(null);

  const [score, setScore] = useState({
    runs: 0,
    wickets: 0,
    overs: '0.0',
    legalBalls: 0,
    runRate: 0,
    innings: 1
  });

  const [balls, setBalls] = useState([]);
  const [leader, setLeader] = useState([]);
  const [messages, setMessages] = useState([]);

  const [tab, setTab] = useState('live');
  const [auth, setAuth] = useState('login');

  const [form, setForm] = useState({
    name: '',
    email: '',
    password: ''
  });

  const [chat, setChat] = useState('');
  const [question, setQuestion] = useState('');
  const [answer, setAnswer] = useState('');
  const [pred, setPred] = useState('6-10');

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState('');

  const socket = useRef(null);
  const activeMatchRef = useRef(null);
  const matchId = match?.id;

  useEffect(() => {
    const handleExpiredSession = () => {
      setUser(null);
      setAuth('login');
      setTab('account');
      setAnswer('');
      setError('Your session expired. Please sign in again.');
    };

    window.addEventListener(AUTH_EXPIRED_EVENT, handleExpiredSession);
    return () => {
      window.removeEventListener(AUTH_EXPIRED_EVENT, handleExpiredSession);
    };
  }, []);

  // Refresh match data
  const refresh = async (targetMatchId = activeMatchRef.current) => {
    if (!targetMatchId) return;

    try {
      const [s, b, l, c] = await Promise.all([
        req(`/api/matches/${targetMatchId}/score`),
        req(`/api/matches/${targetMatchId}/balls?since=0`),
        req(`/api/matches/${targetMatchId}/leaderboard`),
        req(`/api/matches/${targetMatchId}/chat`)
      ]);

      if (activeMatchRef.current !== targetMatchId) return;

      const currentBalls = b.balls || [];
      setScore(s);
      setBalls(currentBalls);
      setLeader(l.leaderboard || []);
      setMessages(c.messages || []);

      localStorage.setItem(
        `kb_last_seq_${targetMatchId}`,
        String(currentBalls.at(-1)?.seq || 0)
      );
      setError('');

    } catch (e) {
      if (activeMatchRef.current === targetMatchId) setError(e.message);
    }
  };

  // Follow the backend's active match and refresh its scoreboard.
  useEffect(() => {
    let cancelled = false;
    let syncing = false;

    const syncActiveMatch = async () => {
      if (syncing) return;
      syncing = true;

      try {
        const result = await req('/api/matches/active');
        if (cancelled) return;

        const nextMatch = result.match;
        const changed = activeMatchRef.current !== nextMatch.id;
        activeMatchRef.current = nextMatch.id;
        setMatch(nextMatch);

        if (nextMatch.status !== 'live') {
          setTab(current => current === 'predict' ? 'live' : current);
        }

        if (changed) {
          setScore({
            runs: 0,
            wickets: 0,
            overs: '0.0',
            legalBalls: 0,
            runRate: 0,
            innings: 1
          });
          setBalls([]);
          setLeader([]);
          setMessages([]);
          setAnswer('');
          setError('');
          setTab('live');
          await refresh(nextMatch.id);
          return;
        }

        const [nextScore, nextLeaderboard] = await Promise.all([
          req(`/api/matches/${nextMatch.id}/score`),
          req(`/api/matches/${nextMatch.id}/leaderboard`)
        ]);
        if (cancelled || activeMatchRef.current !== nextMatch.id) return;
        setScore(nextScore);
        setLeader(nextLeaderboard.leaderboard || []);
      } catch (e) {
        if (!cancelled) setError(e.message);
      } finally {
        syncing = false;
      }
    };

    syncActiveMatch();
    const timer = setInterval(syncActiveMatch, 5000);

    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, []);

  // WebSocket connection
  useEffect(() => {
    if (!matchId) return undefined;

    let ws;
    let retry;
    let stopped = false;
    const seqKey = `kb_last_seq_${matchId}`;

    const connect = () => {
      if (stopped) return;

      const since = Number(localStorage.getItem(seqKey) || 0);

      ws = new WebSocket(
        API.replace(/^http/, 'ws') +
        `/ws?matchId=${encodeURIComponent(matchId)}&since=${since}`
      );

      socket.current = ws;

      ws.onmessage = e => {
        try {
          const m = JSON.parse(e.data);
          if (activeMatchRef.current !== matchId) return;

          if (m.type === 'ball') {
            setBalls(old =>
              old.some(x => x.seq === m.seq)
                ? old
                : [...old, m.ball].sort((a, b) => a.seq - b.seq)
            );

            const lastSeq = Number(localStorage.getItem(seqKey) || 0);
            localStorage.setItem(seqKey, String(Math.max(lastSeq, m.seq)));

            req(`/api/matches/${matchId}/score`)
              .then(nextScore => {
                if (activeMatchRef.current === matchId) setScore(nextScore);
              })
              .catch(() => {});
          }

          if (m.type === 'commentary') {
            setBalls(old =>
              old.map(b =>
                b.seq === m.seq
                  ? { ...b, commentary: m.commentary }
                  : b
              )
            );
          }

          if (m.type === 'chat') {
            setMessages(old =>
              old.some(x => x.id === m.message.id)
                ? old
                : [...old, m.message].slice(-100)
            );
          }

        } catch (err) {
          console.error('WebSocket message error:', err);
        }
      };

      ws.onclose = () => {
        if (!stopped) {
          retry = setTimeout(connect, 1200);
        }
      };

      ws.onerror = () => {
        ws.close();
      };
    };

    connect();

    return () => {
      stopped = true;
      clearTimeout(retry);
      ws?.close();
    };
  }, [matchId]);

  // Signup and login
  const submitAuth = async e => {
    e.preventDefault();

    setBusy(true);
    setError('');

    try {
      const d = await req(`/api/auth/${auth}`, {
        method: 'POST',
        body: JSON.stringify(form)
      });

      localStorage.setItem('kb_token', d.token);
      localStorage.setItem('kb_user', JSON.stringify(d.user));

      setUser(d.user);

      refresh();

    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  };

  // Logout
  const logout = () => {
    localStorage.removeItem('kb_token');
    localStorage.removeItem('kb_user');

    setUser(null);
    setTab('live');
    setAnswer('');
  };

  // Send chat message
  const sendChat = async e => {
    e.preventDefault();

    if (!matchId || !chat.trim()) return;

    try {
      await req(`/api/matches/${matchId}/chat`, {
        method: 'POST',
        body: JSON.stringify({
          text: chat.trim()
        })
      });

      setChat('');

    } catch (e) {
      setError(e.message);
    }
  };

  // Ask the match
  const ask = async e => {
    e.preventDefault();

    if (!matchId || !question.trim()) return;

    setAnswer('Thinking...');

    try {
      const d = await req(`/api/matches/${matchId}/ask`, {
        method: 'POST',
        body: JSON.stringify({ question })
      });

      setAnswer(d.answer || 'No answer available.');

    } catch (e) {
      setAnswer(e.message);
    }
  };

  // Prediction
  const predict = async () => {
    if (!matchId || match?.status !== 'live') {
      setError('Predictions are closed for this match.');
      return;
    }

    const legalBalls = Number(score.legalBalls || 0);

    const completedOvers = Math.floor(legalBalls / 6);
    const ballsInCurrentOver = legalBalls % 6;

    const over =
      completedOvers + 1 + (ballsInCurrentOver > 0 ? 1 : 0);

    if (over > 20) {
      setError(`Over ${over} is invalid. This match has no further overs.`);
      return;
    }

    try {
      await req(`/api/matches/${matchId}/predictions`, {
        method: 'POST',
        body: JSON.stringify({
          innings: Number(score.innings || 1),
          over,
          bucket: pred
        })
      });

      setError('Prediction submitted successfully!');

    } catch (e) {
      setError(e.message);
    }
  };

  // Correct cricket overs calculation
  const legalBalls = Math.max(
    0,
    Number(score.legalBalls || 0)
  );

  const displayOvers =
    `${Math.floor(legalBalls / 6)}.${legalBalls % 6}`;

  const latest = useMemo(
    () => [...balls].reverse().slice(0, 12),
    [balls]
  );

  const currentInnings = Number(score.innings || 1);

  const currentInningsBalls = balls.filter(
    b => Number(b.innings) === currentInnings
  );

  const totalSix = currentInningsBalls.filter(
    b => b.runs === 6
  ).length;

  const totalFour = currentInningsBalls.filter(
    b => b.runs === 4
  ).length;

  const nextOver =
    Math.floor(legalBalls / 6) +
    (legalBalls % 6 === 0 ? 1 : 2);
  const teamA = match?.team_a || 'India';
  const teamB = match?.team_b || 'Australia';
  const teamFlag = team => ({
    India: '🇮🇳',
    Australia: '🇦🇺'
  }[team] || '🏏');
  const matchStatus = match?.status || 'loading';
  const matchStatusLabel = matchStatus === 'loading'
    ? 'LOADING'
    : matchStatus.toUpperCase();
  const inningsLabel = currentInnings === 1
    ? '1st'
    : currentInnings === 2
      ? '2nd'
      : `${currentInnings}th`;

  return (
    <div className="app">

      <header className="top">

        <div className="brand">
          <div className="logo">
            K<span>•</span>
          </div>

          <div>
            <b>KRIKBUZZ <em>LIVE</em></b>
            <small>THE MATCH CENTRE</small>
          </div>
        </div>

        <div className="topright">

          <span className={`livepill ${matchStatus === 'live' ? '' : 'offlinepill'}`}>
            <i /> {match ? `${matchStatusLabel} · ${match.id.toUpperCase()}` : 'LOADING MATCH'}
          </span>

          {user ? (
            <>
              <span className="user">
                {user.name}
                <small> · {user.role}</small>
              </span>

              <button
                className="iconbtn"
                onClick={logout}
                title="Logout"
              >
                <LogOut size={17} />
              </button>
            </>
          ) : (
            <button
              className="signin"
              onClick={() => setTab('account')}
            >
              <LogIn size={16} /> Sign in
            </button>
          )}

        </div>
      </header>

      <main>

        {/* Match scoreboard */}

        <section className={`hero ${matchStatus === 'completed' ? 'completed' : ''}`}>

          <div className="hero-tag">
            <Radio size={14} />
            INTERNATIONAL FRIENDLY · {matchStatusLabel}
          </div>

          <div className="matchtitle">

            <div>
              <span className="flag">{teamFlag(teamA)}</span>
              <h1>{teamA.slice(0, 3).toUpperCase()}</h1>
              <small>{teamA.toUpperCase()}</small>
            </div>

            <div className="versus">
              <span>VS</span>
              <b>
                {matchStatus === 'completed'
                  ? 'MATCH COMPLETE'
                  : `${inningsLabel} INNINGS`}
              </b>
            </div>

            <div>
              <span className="flag">{teamFlag(teamB)}</span>
              <h1>{teamB.slice(0, 3).toUpperCase()}</h1>
              <small>{teamB.toUpperCase()}</small>
            </div>

          </div>

          <div className="scoreline">

            <strong>
              {score.runs}
              <small>/{score.wickets}</small>
            </strong>

            <span>
              {displayOvers}
              <small> OVERS</small>
            </span>

            <span className="rr">
              CRR
              <b>{Number(score.runRate || 0).toFixed(2)}</b>
            </span>

          </div>

          <div className="herofoot">

            <span>
              ● {legalBalls} LEGAL BALLS BOWLED
            </span>

            <span>
              BOUNDARIES: {totalFour}×4 · {totalSix}×6
            </span>

          </div>

        </section>

        {error && (
          <div className="notice" role="status">
            {error}

            <button onClick={() => setError('')}>
              ×
            </button>
          </div>
        )}

        {/* Navigation */}

        <nav className="tabs">

          {[
            ['live', Activity, 'Live centre'],
            ['predict', Target, 'Predictions'],
            ['leader', Trophy, 'Leaderboard'],
            ['chat', MessageCircle, 'Fan chat'],
            ['ask', BrainCircuit, 'Ask match'],
            ['account', ShieldCheck, 'Account']
          ].map(([id, I, label]) => (

            <button
              key={id}
              className={tab === id ? 'active' : ''}
              disabled={id === 'predict' && matchStatus !== 'live'}
              onClick={() => setTab(id)}
            >
              <I size={16} />
              {label}
            </button>

          ))}

        </nav>

        {/* Live centre */}

        {tab === 'live' && (

          <div className="layout">

            <section className="panel feed">

              <div className="panelhead">

                <div>
                  <span className="eyebrow">BALL BY BALL</span>
                  <h2>Live commentary</h2>
                </div>

                <span className="livepill">
                  <i /> AUTO UPDATING
                </span>

              </div>

              {latest.length ? latest.map(b => (

                <article className="delivery" key={b.seq}>

                  <div className="ballno">
                    {b.over_no}.{b.ball_no}
                  </div>

                  <div className="deliverymain">

                    <b>
                      {b.wicket
                        ? 'WICKET'
                        : b.runs === 6
                          ? 'SIX!'
                          : b.runs === 4
                            ? 'FOUR!'
                            : `${b.runs + b.extras} RUN${b.runs + b.extras === 1 ? '' : 'S'}`
                      }
                    </b>

                    <p>
                      {b.commentary || `${b.batter} · ${b.bowler}`}
                    </p>

                    <small>
                      {b.batter} · {b.bowler}
                    </small>

                  </div>

                  <div className={`runbadge ${b.wicket ? 'out' : b.runs >= 4 ? 'boundary' : ''}`}>
                    {b.wicket ? 'W' : b.runs + b.extras}
                  </div>

                </article>

              )) : (
                <div className="empty">
                  Waiting for the first delivery...
                </div>
              )}

            </section>

            <aside className="side">

              <section className="panel">

                <div className="panelhead">

                  <div>
                    <span className="eyebrow">MATCH SNAPSHOT</span>
                    <h2>At a glance</h2>
                  </div>

                  <Zap size={18} />

                </div>

                <div className="statgrid">

                  <div>
                    <small>RUNS</small>
                    <b>{score.runs}</b>
                  </div>

                  <div>
                    <small>WICKETS</small>
                    <b>{score.wickets}</b>
                  </div>

                  <div>
                    <small>OVERS</small>
                    <b>{displayOvers}</b>
                  </div>

                  <div>
                    <small>RUN RATE</small>
                    <b>{Number(score.runRate || 0).toFixed(2)}</b>
                  </div>

                </div>

              </section>

              <section className="panel mini">

                <span className="eyebrow">LIVE EXPERIENCE</span>

                <h2>Every ball. Every fan.</h2>

                <p>
                  Connected fans receive deliveries in real time.
                  Reconnects replay missed sequence numbers.
                </p>

                <button className="textbtn" onClick={() => refresh()}>
                  Sync match data <RefreshCw size={14} />
                </button>

              </section>

            </aside>

          </div>

        )}

        {/* Predictions */}

        {tab === 'predict' && (

          <section className="panel contentpanel">

            <span className="eyebrow">MAKE YOUR CALL</span>

            <h2>Predict the next over</h2>

            <p className="muted">
              Choose the total runs bucket for over {nextOver}.
              One prediction per fan per over.
              Predictions lock when the over starts.
            </p>

            <div className="buckets">

              {['0-5', '6-10', '11+'].map(x => (

                <button
                  onClick={() => setPred(x)}
                  className={pred === x ? 'chosen' : ''}
                  key={x}
                >
                  <b>{x}</b>

                  <small>
                    {x === '0-5'
                      ? 'A quiet over'
                      : x === '6-10'
                        ? 'Steady scoring'
                        : 'Big over'
                    }
                  </small>

                </button>

              ))}

            </div>

            <button
              className="primary"
              disabled={!user || matchStatus !== 'live'}
              onClick={predict}
            >
              {!user
                ? 'Sign in to predict'
                : matchStatus === 'live'
                  ? 'Submit prediction'
                  : 'Predictions closed'}
              <ChevronRight size={17} />
            </button>

            <p className="hint">
              Scoring: 10 points for exact bucket ·
              3 points for adjacent bucket.
            </p>

          </section>

        )}

        {/* Leaderboard */}

        {tab === 'leader' && (

          <section className="panel contentpanel">

            <span className="eyebrow">FAN RANKINGS</span>

            <h2>Prediction leaderboard</h2>

            <div className="tablehead">
              <span>RANK / FAN</span>
              <span>POINTS</span>
            </div>

            {leader.length ? leader.map((u, i) => (

              <div className="rankrow" key={u.id}>

                <b className="rank">
                  {String(i + 1).padStart(2, '0')}
                </b>

                <span>
                  {u.name}
                  <small>{u.predictions} predictions</small>
                </span>

                <strong>
                  {u.points}
                  <small> PTS</small>
                </strong>

              </div>

            )) : (
              <div className="empty">
                No predictions scored yet. Be the first!
              </div>
            )}

          </section>

        )}

        {/* Fan chat */}

        {tab === 'chat' && (

          <section className="panel contentpanel">

            <span className="eyebrow">FAN ZONE</span>

            <h2>Match day chat</h2>

            <p className="muted">
              Keep it fun. Messages are rate-limited and moderated.
            </p>

            <div className="chatbox">

              {messages.map(m => (

                <div className="chatmsg" key={m.id}>

                  <b>{m.name}</b>
                  <p>{m.text}</p>

                  <small>
                    {new Date(m.created_at).toLocaleTimeString()}
                  </small>

                </div>

              ))}

            </div>

            <form className="sendrow" onSubmit={sendChat}>

              <input
                value={chat}
                onChange={e => setChat(e.target.value)}
                maxLength="500"
                placeholder={user ? 'Share your match reaction...' : 'Sign in to join the chat'}
                disabled={!user}
              />

              <button
                className="primary"
                disabled={!user || !chat.trim()}
              >
                <Send size={17} />
              </button>

            </form>

            <small className="hint">
              Maximum 5 messages per 10 seconds.
              Abusive content is blocked.
            </small>

          </section>

        )}

        {/* Ask the match */}

        {tab === 'ask' && (

          <section className="panel contentpanel">

            <span className="eyebrow">AI MATCH ASSISTANT</span>

            <h2>Ask the match</h2>

            <p className="muted">
              Answers are grounded in recorded deliveries.
              If the data cannot answer, Krikbuzz says so.
            </p>

            <form className="askrow" onSubmit={ask}>

              <input
                value={question}
                onChange={e => setQuestion(e.target.value)}
                placeholder="Who is the top scorer?"
              />

              <button
                className="primary"
                disabled={!user || question.length < 3}
              >
                Ask <ChevronRight size={16} />
              </button>

            </form>

            {answer && (

              <div className="answer">
                <BrainCircuit size={20} />
                <p>{answer}</p>
              </div>

            )}

            <div className="suggestions">

              <button onClick={() => setQuestion('Who is the top scorer?')}>
                Who is the top scorer?
              </button>

              <button onClick={() => setQuestion('How many total runs?')}>
                How many total runs?
              </button>

              <button onClick={() => setQuestion('How many wickets have fallen?')}>
                How many wickets?
              </button>

            </div>

            {!user && (
              <p className="hint">
                Sign in to use Ask the Match.
              </p>
            )}

          </section>

        )}

        {/* Account */}

        {tab === 'account' && (

          <section className="panel authpanel">

            <span className="eyebrow">YOUR KRIKBUZZ ACCOUNT</span>

            {user ? (

              <>
                <h2>Welcome, {user.name}</h2>

                <p className="muted">
                  Signed in as {user.email} · {user.role}
                </p>

                <button className="primary" onClick={logout}>
                  Log out <LogOut size={16} />
                </button>
              </>

            ) : (

              <>

                <h2>
                  {auth === 'login'
                    ? 'Welcome back'
                    : 'Create your fan account'
                  }
                </h2>

                <div className="authswitch">

                  <button
                    className={auth === 'login' ? 'selected' : ''}
                    onClick={() => setAuth('login')}
                  >
                    Login
                  </button>

                  <button
                    className={auth === 'signup' ? 'selected' : ''}
                    onClick={() => setAuth('signup')}
                  >
                    Sign up
                  </button>

                </div>

                <form onSubmit={submitAuth} className="authform">

                  {auth === 'signup' && (

                    <input
                      placeholder="Your name"
                      value={form.name}
                      onChange={e => setForm({ ...form, name: e.target.value })}
                      required
                      minLength="2"
                    />

                  )}

                  <input
                    type="email"
                    placeholder="Email address"
                    value={form.email}
                    onChange={e => setForm({ ...form, email: e.target.value })}
                    required
                  />

                  <input
                    type="password"
                    placeholder="Password (8+ characters)"
                    value={form.password}
                    onChange={e => setForm({ ...form, password: e.target.value })}
                    required
                    minLength="8"
                  />

                  <button className="primary" disabled={busy}>
                    {busy
                      ? 'Please wait...'
                      : auth === 'login'
                        ? 'Login'
                        : 'Create account'
                    }
                    <ChevronRight size={17} />
                  </button>

                </form>

              </>

            )}

          </section>

        )}

        <footer>
          KRIKBUZZ LIVE
          <span> · </span>
          Built for the love of cricket
          <span> · </span>
          Demo match simulator
        </footer>

      </main>

    </div>
  );
}

createRoot(document.getElementById('root')).render(<App />);
