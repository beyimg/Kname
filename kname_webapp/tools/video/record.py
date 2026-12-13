# -*- coding: utf-8 -*-
"""이름 하나로 틱톡·릴스용 완성 영상(1080×1920, 나레이션·발음·자막 그림 포함)을 만든다.

    python tools/video/record.py --name "Taylor Swift" --out taylor.mp4 \
        --hook-media photos/taylor.jpg --hook-credit "Photo: Paolo V / CC BY 2.0"

전제: 로컬 Flask 가 http://127.0.0.1:5078 (SITE_URL=https://kname.onrender.com) 로 떠 있고,
      playwright(chromium)·ffmpeg 가 있다. 발음 mp3 는 운영 /api/tts, 나레이션은 운영 /api/narrate
      (환경변수 KNAME_VIDEO_TOKEN)에서 받는다. 토큰이 없으면 나레이션 자리는 무음으로 채워 박자만 맞춘다.

흐름: 앱 변환 결과 → 나레이션 대본(자동) → 문장별 mp3 + 길이 → 장면 길이를 그 길이로 정해 /demo 녹화
      (CDP screencast) → 박자(KDEMO) + 글자 위치(layout) → overlay.html 프레임 → 소리 전부 제 시각에 → mp4.
장면: 훅(사진+캡션) → 입력 → 결과 앞면(이름 발음+음절 밑줄, 성/이름 표시, 한 줄 뜻) → 뒷면(뜻) →
      Why this name 두 화면 → 아웃트로.
사전 밖 이름: 먼저 `--pull` 로 운영 서버 결과를 로컬 캐시에 받아 온다(토큰 필요), 그 뒤 로컬 Flask 재시작.
"""
import argparse, asyncio, base64, glob, hashlib, json, os, re, shutil, subprocess, sys, urllib.parse, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(os.path.dirname(HERE))
os.chdir(BASE); sys.path.insert(0, BASE); sys.path.insert(0, os.path.join(BASE, 'lib')); sys.path.insert(0, os.path.join(BASE, 'data'))
BASE_URL = os.environ.get('DEMO_BASE', 'http://127.0.0.1:5078')
PROD = os.environ.get('KNAME_PROD_URL', 'https://kname.onrender.com').rstrip('/')
TOKEN = os.environ.get('KNAME_VIDEO_TOKEN', '')
FPS = 30
SEX = {'f': '여', 'm': '남', 'x': 'other'}
AUDIO_DIR = 'demo_audio'
_HANGUL = re.compile(r'[가-힣]+')
_CJK_PAREN = re.compile(r'\s*\([^()]*[一-鿿가-힣][^()]*\)')


# ───────────────────────────── 유틸
def dur(path):
    out = subprocess.run(['ffprobe', '-v', 'error', '-show_entries', 'format=duration', '-of', 'csv=p=0', path],
                         capture_output=True, text=True).stdout.strip()
    return float(out) if out else 0.0


def voiced_span(path):
    """mp3 안에서 실제로 소리가 나는 구간(초). 앞뒤 무음을 빼고 음절 밑줄을 맞춘다."""
    out = subprocess.run(['ffmpeg', '-v', 'info', '-i', path, '-af', 'silencedetect=n=-38dB:d=0.08', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr
    total = dur(path)
    ends = [float(x) for x in re.findall(r'silence_end: ([0-9.]+)', out)]
    starts = [float(x) for x in re.findall(r'silence_start: ([0-9.]+)', out)]
    v0 = ends[0] if (starts and starts[0] < 0.05 and ends) else 0.0
    v1 = starts[-1] if (starts and starts[-1] > v0 + 0.2 and (not ends or ends[-1] < starts[-1] + 0.05 or ends[-1] >= total - 0.05)) else total
    if v1 - v0 < 0.25:
        v0, v1 = 0.0, total
    return v0, v1


def http_json(url, body=None, timeout=60):
    req = urllib.request.Request(url, data=json.dumps(body).encode('utf-8') if body is not None else None,
                                 headers={'Content-Type': 'application/json', 'X-Video-Token': TOKEN})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode('utf-8'))


def download(url, dst):
    if url.startswith('/'):
        url = PROD + urllib.parse.quote(url)
    with urllib.request.urlopen(url, timeout=60) as r:
        open(dst, 'wb').write(r.read())
    return dst


def fetch_tts(given):
    os.makedirs(AUDIO_DIR, exist_ok=True)
    dst = os.path.join(AUDIO_DIR, f'{given}.mp3')
    if os.path.exists(dst):
        return dst
    d = http_json(f'{PROD}/api/tts?name={urllib.parse.quote(given)}')
    return download(d['url'], dst) if d.get('url') else None


KO_VOICE = os.environ.get('KNAME_KO_VOICE', 'ko-KR-Chirp3-HD-Aoede')   # 한국어 조각: 구글 이름 → ElevenLabs 서버에선 기본 목소리(Danbi)
# 영어 조각 목소리(ElevenLabs voice ID). 한국어 네이티브 목소리(Danbi)로 영어를 읽히면 억양이 남아서(2026-10-04 민우님 지적)
# 영어는 영어 네이티브 목소리로 읽힌다. ElevenLabs 기본 제공 목소리(계정마다 그대로 있음):
#   Jessica cgSgspJ2msm6clMCkdW9 (미국, 밝고 장난기)  Laura FGY2WhTYpPnrIDTdsKH5 (미국, 발랄)  Sarah EXAVITQu4vr4xnSDxMaL (미국, 부드러움)
#   Matilda XrExE9yKIg1WjnnlVkGX (미국, 따뜻함)        Lily pFZP5JQG7iQjIQuC4Bku (영국)
EN_VOICES = {'jessica': 'cgSgspJ2msm6clMCkdW9', 'laura': 'FGY2WhTYpPnrIDTdsKH5', 'sarah': 'EXAVITQu4vr4xnSDxMaL',
             'matilda': 'XrExE9yKIg1WjnnlVkGX', 'lily': 'pFZP5JQG7iQjIQuC4Bku', 'danbi': ''}
TEMPO_BY_SCENE = {'input': 1.1, 'hook': 1.0, 'result': 1.0}           # 장면별 영어 배속(나머지는 --tempo). 훅·결과 문장은 원속도(이름까지 기다림을 줄인다, 2026-10-14)
EN_VOICE = os.environ.get('KNAME_EN_VOICE', 'danbi')          # 기본: 한국어와 같은 목소리(민우님 결정 2026-10-04)
ENGINE = 'google'                                                      # 서버가 알려준다: google | elevenlabs
GAP = 0.12                                                            # (구버전 호환)
END_STICKER = True                                                    # 짧은 판 마무리(민우님 2026-11-26): 맛보기(뒷면·WHY 컷)·"Curious why…" 없이 앞면에 스티커 캡션 + 한마디
END_LINE = "Send this to a fan, and try your name too! Link in bio."        # 스티커 문구: Send this to a fan 💌 / Try your name too! ✨ / 🔗 link in bio (overlay.html #endStk)
SHORT_WHY = "Curious what each syllable means, and why this name? The full story is on the website. Link in the caption, and try your name too!"   # 짧은 판 마무리(2026-10-24): 결과 페이지 링크는 게시물 본문에
CAP_Y = {'back': 1440}                                                            # 장면 → 자막 상단 y(px). 기본 1290
GAP_IN, GAP_COMMA, GAP_END = 0.08, 0.2, 0.42                          # 문장 안 조각 사이 / 쉼표·대시 뒤 / 문장이 끝난 뒤 쉼(초)
GAP_ELLIPSIS = 0.2                                                    # "…is…" 처럼 뜸 들이는 조각 뒤(이름 공개 직전). 0.7 → 0.35 → 0.2 (2026-10-14)


def part_texts(spec):
    parts = spec if isinstance(spec, list) else [spec]
    return [(p.get('text', '') if isinstance(p, dict) else p) for p in parts]


def part_gaps(spec):
    """한 장면의 조각 사이 쉼 — 문장이 끝나는(.!?) 조각 뒤는 길게, 문장 중간은 짧게."""
    t = part_texts(spec)
    ends = [isinstance(p, dict) and bool(p.get('end')) for p in spec][:-1]   # 한국어 조각이 문장 끝이면(유명인 이름) 긴 쉼
    pauses = [(p.get('pause') if isinstance(p, dict) else None) for p in spec][:-1]   # 조각이 직접 정한 뜸(이름 공개 직전 — 말줄임표 대신, 2026-10-16)
    return [GAP_END if e else float(pz) if pz is not None else GAP_ELLIPSIS if re.search(r'(\u2026|\.\.\.)\s*$', x) else
            GAP_END if re.search(r'[.!?]["\u201d\u2019\']?\s*$', x) else (GAP_COMMA if re.search(r'[,;:\u2014]\s*$', x) else GAP_IN) for x, e, pz in zip(t[:-1], ends, pauses)]


def en_context(spec):
    """영어 조각마다 앞뒤 문장 전체를 숨은 문맥으로 — 조각이 따로 합성돼도 문장 하나처럼 이어 읽히게(ElevenLabs previous_text/next_text).
    한국어 조각은 로마자(rom)로 바꿔 넣는다."""
    parts = spec if isinstance(spec, list) else [spec]
    txt = [(p.get('rom') or p.get('text', '')) if isinstance(p, dict) else p for p in parts]
    ctx = []
    for i in range(len(parts)):
        ctx.append((' '.join(txt[:i])[-300:], ' '.join(txt[i + 1:])[:300]))
    return ctx


_ROM_D = None                                                       # build_lines 가 현재 변환 결과를 넣는다
KO_FRAMES = ['{p}. {t}. 이렇게 읽어요.', '{p}. {t}. 이렇게 불러요.', '{p} — {t} — 이렇게 읽어요.']   # 마침표 틀 우선(2026-10-16): 대시 틀은 가끔 글자를 덧붙여 읽는다('— 서 —' → '에서'). 대시 틀 하나는 쉼이 안 생길 때의 예비
KO_FRAMES_SYL = KO_FRAMES + ['{p}. {t}. 이렇게 발음해요.', '{p}. {t}. 이렇게 읽습니다.',
                             '{p} — {t} — 이렇게 불러요.']   # 한 글자는 테이크 6개(짧게 잘리는 일이 잦다) — 가장 길게 읽힌 것을 고른다. '— 라고 읽어요'·쉼표 틀은 뺐다(덧붙여 읽음 / 쉼이 안 생김)
KO_FRAMES_SYL_MORE = ['{p} <break time="0.5s" /> {t}. <break time="0.5s" /> 이렇게 읽어요.', '{p}. {t}! 이렇게 읽어요.',
                      '{p}. {t}, 하고 읽어요.']   # 기본 테이크가 전부 듣기 검사(ASR)에 떨어졌을 때만 더 받는 틀(2026-10-18). <break> 는 ElevenLabs 가 쉼으로 읽는다
KO_ASR_DIR = os.environ.get('KNAME_ASR_DIR', '/home/claude/work/asr/sherpa-onnx-zipformer-korean-2024-06-24')   # 한국어 음성인식 모델(sherpa-onnx zipformer). 없으면 듣기 검사 없이 전처럼 고른다
KO_SYL_STRETCH = 1.45                                                 # 한 글자 조각 길이 배수(음높이 유지). 1.1 → 1.21 → 1.45 (민우님 2026-10-13: 1.2배 더)
KO_SYL_FROM_FULL = False                                              # 낱글자를 이름 전체 발음에서 잘라 쓰면(True) 잘린 소리가 뭉개져 안 들린다(민우님 2026-10-14, 정서하) → 글자마다 문장 틀로 따로 읽힌다
KO_SYL_MIN = 0.34                                                     # 한 글자 소리 길이 최소(초) — Danbi 는 낱글자를 0.12~0.2s 로 짧게 읽는다


KO_NAME_FX = {}                                                       # 결과 이름 소리 가공 없음. rubberband(속도·음높이)를 걸면 목소리 자체가 달라진다 — 민우님 2026-10-14: "TTS 목소리 그대로"
KO_MATCH = False                                                      # 한국어 조각 음높이·크기 맞춤(rubberband+volume)도 끔 — 같은 이유. 켜면 ko_match_all 이 돈다
KO_MATCH_PITCH = (0.85, 1.4)                                          # 음높이 배율 허용 범위
NAME_GAIN = 1.10                                                      # "X's Korean name is ○○○" 의 한국 이름 소리만 10% 크게(민우님 2026-10-24). 다른 조각은 그대로
KO_MATCH_GAIN = (0.5, 2.5)                                            # 소리 크기 배율 허용 범위
KO_WORD_STRETCH = 1.2                                                 # 두 글자 이상 한국어 조각(성/이름 소개의 '서하' 등) 길이 배수 — 결과 이름(fx)은 제외


def ko(text, prev='한국 이름은', nxt=None, full=None, idx=None, fx=None, stretch=None):
    """한국어로 읽을 세그먼트. ElevenLabs 는 글자만 주거나 숨은 문맥(prev/next)만 주면 영어식·높은 톤으로
    읽는 일이 잦다 → **한국어 문장 전체**('성은 — 서 — 이렇게 읽어요.')를 읽힌 뒤 가운데(— … —)만 잘라 쓴다.
    frame = 앞에 붙는(말하지 않는) 한국어 문맥."""
    d = {'text': text, 'lang': 'ko-KR', 'voice': KO_VOICE}
    if _ROM_D is not None:
        d['rom'] = romanize_text(text, _ROM_D)                  # 영어 조각의 문맥(말하지 않는 앞뒤 글)에 쓴다
    if ENGINE == 'elevenlabs':
        d['frame'] = prev.rstrip(', ')
        if full and len(text) == 1 and text in full and KO_SYL_FROM_FULL:
            d['full'] = full                                   # 낱글자는 이름 전체 발음에서 잘라 쓴다(민우님 2026-10-07: 낱글자 단독은 영어식으로 읽힘)
            d['idx'] = idx if idx is not None else full.index(text)
    if fx:
        d['fx'] = dict(fx)                                     # 잘라 낸 뒤 rubberband 로 속도·음높이를 바꾼다
    if stretch is not None:
        d['stretch'] = float(stretch)                          # 길이 배수를 직접 지정(1.0 = 원래대로, 최소 길이도 안 건다)
    return d


def _rms_env(path, hop=0.005):
    """5ms 간격 RMS 포락선(numpy)."""
    import numpy as np
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32); n = int(16000 * hop)
    env = np.array([np.sqrt((x[i:i + n] ** 2).mean()) for i in range(0, len(x) - n, n)])
    return env, hop


def syllable_from_full(full_path, full_text, idx, ndir, key):
    """이름 전체 발음 클립에서 idx 번째 글자를 잘라 낸다. 글자 경계는 균등 분할 자리 근처(±30%)에서 에너지가 가장 낮은 곳으로 맞춘다."""
    try:
        import numpy as np
    except ImportError:
        return None
    out = os.path.join(ndir, f'syl_{key}.mp3')
    if os.path.exists(out):
        return out
    a, b = voiced_span(full_path)
    n = max(1, len(re.findall(r'[가-힣]', full_text)))
    L = (b - a) / n
    env, hop = _rms_env(full_path)
    def valley(t, lo, hi):
        i0, i1 = max(0, int(lo / hop)), min(len(env) - 1, int(hi / hop))
        if i1 <= i0:
            return t
        j = i0 + int(np.argmin(env[i0:i1]))
        return j * hop
    s0 = a if idx == 0 else valley(a + idx * L, a + idx * L - 0.3 * L, a + idx * L + 0.3 * L)
    e0 = b if idx == n - 1 else valley(a + (idx + 1) * L, a + (idx + 1) * L - 0.3 * L, a + (idx + 1) * L + 0.3 * L)
    pre = 0.03 if idx == 0 else 0.0
    post = 0.08 if idx == n - 1 else 0.0
    fade = 0.05
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', full_path, '-af',
                    f'atrim={max(0, s0 - pre):.3f}:{e0 + post:.3f},asetpts=PTS-STARTPTS,afade=t=in:d=0.012,afade=t=out:st={max(0.0, (e0 + post) - max(0, s0 - pre) - fade):.3f}:d={fade}',
                    '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', out], check=True)
    return out


def _pitch_mean(path, a=None, b=None):
    """[a,b] 구간의 평균 음높이(Hz). numpy 가 없으면 None."""
    try:
        import numpy as np
    except ImportError:
        return None
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32)
    if a is not None:
        x = x[int(a * 16000):int(b * 16000)]
    n, h, sr, vals = 640, 160, 16000, []
    for i in range(0, len(x) - n, h):
        f = x[i:i + n]
        if np.sqrt((f ** 2).mean()) < 0.02:
            continue
        f = f - f.mean(); ac = np.correlate(f, f, 'full')[n - 1:]; ac = ac / (ac[0] + 1e-9)
        lo, hi = sr // 400, sr // 80; k = lo + int(np.argmax(ac[lo:hi]))
        if ac[k] > 0.5:
            vals.append(sr / k)
    return float(np.median(vals)) if vals else None


def _f0_track(path):
    """프레임(10ms)별 음높이(Hz, 무성은 0). numpy 가 없으면 None."""
    try:
        import numpy as np
    except ImportError:
        return None
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32)
    n, h, sr, out = 640, 160, 16000, []
    for i in range(0, len(x) - n, h):
        f = x[i:i + n]
        if np.sqrt((f ** 2).mean()) < 0.02:
            out.append(0.0); continue
        f = f - f.mean(); ac = np.correlate(f, f, 'full')[n - 1:]; ac = ac / (ac[0] + 1e-9)
        lo, hi = sr // 400, sr // 80; k = lo + int(np.argmax(ac[lo:hi]))
        out.append(sr / k if ac[k] > 0.5 else 0.0)
    return np.array(out)


def prosody(path):
    """말투 지표: rng = 음높이 폭(반음, 10~90%), act = 프레임 사이 변화량(생동감), fall = 끝 음이 앞부분보다 얼마나 내려갔나(반음, 음수 = 내려감).
    소리 나는 구간이 짧으면(0.5s 미만) None."""
    f = _f0_track(path)
    if f is None:
        return None
    import numpy as np
    v = f[f > 0]
    if len(v) < 40:
        return None
    st = 12 * np.log2(v / np.median(v))
    sm = np.convolve(st, np.ones(5) / 5, 'valid')
    body = sm[-45:-12].mean() if len(sm) > 50 else sm[:-12].mean()
    return {'rng': float(np.percentile(sm, 90) - np.percentile(sm, 10)), 'act': float(np.abs(np.diff(sm)).mean()), 'hz': float(np.median(v)),
            'fall': float(sm[-12:].mean() - body), 'dur': dur(path)}


_SENT_END = re.compile(r'[.!?]["\u201d\u2019\']?\s*$')


def en_score(m, final, med_dur, mood=None):
    """자연스러움 점수 — 음높이 폭·생동감은 클수록, 문장 끝은 내려갈수록(−3 반음쯤) 좋다. 끝이 올라가거나 늘어지면 감점.
    mood='bright'(마지막 인사 등): 생동감·높은 음(밝음)을 더 쳐주고, 끝은 살짝만 내려가도 된다."""
    if mood == 'bright':
        sc = min(m['rng'], 12) / 12 + 1.2 * min(m['act'], 0.5) / 0.5 + 0.5 * max(-1.0, min(1.0, (m['hz'] - 235) / 35))
        sc -= 0.12 * abs(m['fall'] + 1.5)
        if m['fall'] > 2.5:
            sc -= 0.6
        if med_dur and m['dur'] > 1.25 * med_dur:
            sc -= 0.5
        return sc
    sc = min(m['rng'], 11) / 11 + 0.6 * min(m['act'], 0.45) / 0.45
    if final:
        sc -= 0.18 * abs(m['fall'] + 3)
        if m['fall'] > 1:
            sc -= 0.8
    else:
        sc -= 0.18 * max(0.0, -m['fall'] - 1.5)
    if med_dur and m['dur'] > 1.3 * med_dur:
        sc -= 0.5
    return sc


def en_variants(sp, n):
    """같은 문장을 다른 숨은 문맥으로 n 번 읽히면 억양이 조금씩 다르다 → 그중 고르려는 후보들(첫째는 원본)."""
    prev, nxt = sp.get('prev') or '', sp.get('next') or ''
    if sp.get('mood') == 'bright':                              # 신나는 앞말로 분위기를 띄운다(말하지 않음)
        pv = ['Pretty, right?!', 'I love it! So pretty!', 'Isn\'t that lovely?!', 'Wow, what a beautiful name!',
              'So cute, right?!', 'Yay! Such a pretty name!', 'Oh, I just love this one!', 'Fun, right?!',
              'Amazing! Okay!', 'Ha, so sweet!']
        return [dict(sp, prev=a, next=None) for a in pv[:n]]
    last = re.split(r'(?<=[.!?])\s+', prev.strip())[-1] if prev else ''
    pv = [prev, last, (prev + ' \u2014') if prev else 'Okay.', ('So, ' + prev) if prev else 'So.',
          ('Okay. ' + last) if prev else 'Alright, so.', 'Now, ' + last if last else 'Right.',
          ('Well, ' + last) if prev else 'Well,', ('Yes. ' + last) if prev else 'Yes.', ('Right. ' + prev) if prev else 'Hi!',
          (prev + ' ...') if prev else 'Hey.']
    nv = [nxt, nxt[:90], nxt, nxt[:90], nxt, nxt[:90], nxt, nxt[:90], nxt, nxt[:90]] if nxt else [''] * 10
    out, seen = [], set()
    for a, b in zip(pv, nv):
        key = (a, b)
        if key in seen:
            continue
        seen.add(key)
        out.append(dict(sp, prev=a or None, next=b or None))
        if len(out) >= n:
            break
    return out


def en_best_takes(jobs, ndir, takes, extra=6):
    """jobs = [(sp, 최종경로)] — 영어 조각마다 takes 가지 읽기를 받아 점수가 가장 높은 걸 최종 경로에 둔다.
    고른 결과가 아쉬우면(음높이 폭 < 7반음, 또는 문장 끝이 충분히 안 내려감) 변형을 extra 개 더 받아 다시 고른다.
    (운영 서버에 한 번에 모아서 요청한다. 같은 변형은 서버 캐시라 다시 돈이 들지 않는다.)"""
    import statistics

    def vpath(v):
        return os.path.join(ndir, 'tk_' + hashlib.sha1(json.dumps(v, sort_keys=True, ensure_ascii=False).encode('utf-8')).hexdigest()[:16] + '.mp3')

    def fetch(vs):
        need = [(v, vpath(v)) for v in vs if not os.path.exists(vpath(v))]
        for chunk in [need[i:i + 30] for i in range(0, len(need), 30)]:
            try:
                res = http_json(f'{PROD}/api/narrate', {'lines': [v for v, _ in chunk]}, timeout=300)
                for (v, pth), item in zip(chunk, res.get('items', [])):
                    if item.get('url'):
                        download(item['url'], pth)
            except Exception as e:
                print(f'  테이크 요청 오류: {type(e).__name__}: {e}')

    def choose(sp, vs):
        cand = [(v, vpath(v)) for v in vs if os.path.exists(vpath(v))]
        ms = [(v, pth, prosody(pth)) for v, pth in cand]
        ok = [x for x in ms if x[2]]
        if not ok:
            return cand, None, [], False
        med = statistics.median(x[2]['dur'] for x in ok)
        fin = bool(_SENT_END.search(sp['text']))
        best = max(ok, key=lambda x: en_score(x[2], fin, med, sp.get('mood')))
        poor = (best[2]['rng'] < 7 or (fin and best[2]['fall'] > -1.5)) if sp.get('mood') != 'bright' else (best[2]['act'] < 0.35 or best[2]['rng'] < 8)
        return cand, best, ok, poor

    plan = []
    for sp, final in jobs:
        if (os.path.exists(final) and not os.environ.get('KNAME_RETAKE')) or len(re.findall(r"[A-Za-z0-9']+", sp['text'])) < 3:
            continue                                           # 이미 있음 / 너무 짧은 조각(측정이 불안정)은 원본 그대로
        vs = en_variants(sp, takes + extra)
        plan.append((sp, final, vs))
    fetch([v for _, _, vs in plan for v in vs[:takes]])
    more = [(sp, vs) for sp, _, vs in plan if len(vs) > takes and choose(sp, vs[:takes])[3]]
    if more:
        fetch([v for _, vs in more for v in vs[takes:takes + 2]])                 # 2차: 변형 2개 더
        more = [(sp, vs) for sp, vs in more if len(vs) > takes + 2 and choose(sp, vs[:takes + 2])[3]]
        if more:
            fetch([v for _, vs in more for v in vs[takes + 2:]])                  # 3차: 그래도 아쉬우면 나머지
    pool = {}                                                  # 같은 글귀가 여러 장면에 나오면 후보를 합쳐 쓴다(같은 소리가 두 번 나오지 않게 장면마다 다른 걸 고름)
    for sp, final, vs in plan:
        pool.setdefault(sp['text'], []).extend(vs)
    used = set()
    for sp, final, vs in plan:
        own, best, ok, poor = choose(sp, vs)
        if not own:
            continue
        seen_p, allv = set(), []
        for v in pool[sp['text']]:
            if vpath(v) not in seen_p:
                seen_p.add(vpath(v)); allv.append(v)
        cand, best, ok, poor = choose(sp, [v for v in allv if vpath(v) not in used] or vs)
        if not best:
            shutil.copyfile(own[0][1], final); continue
        used.add(best[1])
        shutil.copyfile(best[1], final)
        for old in glob.glob(final[:-4] + '_x*.mp3'):                  # 배속본은 새 테이크로 다시 만든다
            os.remove(old)
        base = ok[0]
        print(f"  take [{sp['text'][:44]}] {len(ok)}개 중 #{ok.index(best)} (폭 {best[2]['rng']:.1f} 끝 {best[2]['fall']:+.1f}"
              f" ← 원본 폭 {base[2]['rng']:.1f} 끝 {base[2]['fall']:+.1f})")


_ASR = None


def asr_check(path, target):
    """잘라 낸 한국어 조각을 음성인식기로 '들어 보고' 목표 글자로 들리는지. True/False, 인식기가 없으면 None.
    2026-10-18(민우님, Halsey 박예린의 린): 테이크마다 '린'이 '링'으로, '하'가 '아'로 들리는 것이 있어 음높이·길이만으로는
    못 거른다 → 글자 하나는 1회 + 3회 반복(0.4s 쉼)으로 두 번 듣고 둘 다 맞아야 통과.
    (두 글자 이상은 연음 때문에 쓰지 않는다 — _ko_synthesize 가 낱글자에만 건다.)"""
    global _ASR
    if _ASR is None:
        _ASR = False
        try:
            import sherpa_onnx, numpy as np
            if os.path.isdir(KO_ASR_DIR):
                _ASR = sherpa_onnx.OfflineRecognizer.from_transducer(
                    encoder=os.path.join(KO_ASR_DIR, 'encoder-epoch-99-avg-1.int8.onnx'), decoder=os.path.join(KO_ASR_DIR, 'decoder-epoch-99-avg-1.onnx'),
                    joiner=os.path.join(KO_ASR_DIR, 'joiner-epoch-99-avg-1.int8.onnx'), tokens=os.path.join(KO_ASR_DIR, 'tokens.txt'),
                    num_threads=4, decoding_method='greedy_search')
                print(f'  듣기 검사(ASR) 켜짐: {KO_ASR_DIR}')
        except Exception as e:
            print(f'  듣기 검사(ASR) 없음: {type(e).__name__}: {e}')
    if not _ASR:
        return None
    import numpy as np
    raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1', '-ar', '16000', '-'], capture_output=True).stdout
    x = np.frombuffer(raw, np.float32); g = np.zeros(int(16000 * 0.4), np.float32)
    norm = lambda t: re.sub(r'[^가-힣]', '', t)
    tgt = norm(target)
    def hear(y):
        st = _ASR.create_stream(); st.accept_waveform(16000, y); _ASR.decode_stream(st); return norm(st.result.text)
    heard = [hear(np.concatenate([g, x, g]))]
    if len(tgt) == 1:
        heard.append(hear(np.concatenate([g, x, g, x, g, x, g])))
    ok = heard[0] == tgt and (len(tgt) > 1 or heard[1] in (tgt, tgt * 2, tgt * 3))
    return ok, heard


def ko_synthesize(sp, ndir):
    """frame 이 있는 한국어 세그먼트: 문장 전체를 테이크별로 받아 가운데 소리 구간만 잘라 낸 mp3 경로.
    테이크가 여럿이면 문장 전체의 음높이와 가장 가까운(톤이 튀지 않는) 테이크를 고른다.
    sp['fx'] = {'tempo': 0.85, 'pitch': 1.1} 이면 잘라 낸 소리를 rubberband 로 느리게·높게 바꾼다(결과 이름 공개용)."""
    base = _ko_synthesize(sp, ndir)
    fx = sp.get('fx')
    if not base or not fx:
        return base
    tempo, pitch = float(fx.get('tempo', 1.0)), float(fx.get('pitch', 1.0))
    if abs(tempo - 1.0) < 1e-3 and abs(pitch - 1.0) < 1e-3:
        return base
    out = base[:-4] + f'_fx_t{int(round(tempo * 100))}_p{int(round(pitch * 100))}.mp3'
    if not os.path.exists(out):
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', base, '-af',
                        f'rubberband=tempo={tempo:.3f}:pitch={pitch:.3f}:pitchq=quality:transients=smooth',
                        '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', out], check=True)
        print(f'  ko [{sp["text"]}] 속도 ×{tempo} · 음높이 ×{pitch} (rubberband)')
    return out


def _ko_synthesize(sp, ndir):
    text, frame = sp['text'], sp['frame']
    # 캐시 이름에 목소리를 넣는다 — 안 그러면 다른 목소리(Bin 등)로 바꿔도 예전 Danbi 테이크를 그대로 쓴다(2026-12-09). 기본 목소리는 옛 이름 그대로.
    _v = sp.get('voice') or KO_VOICE
    vtag = '' if _v in ('', 'ko-KR-Chirp3-HD-Aoede') else f'|v={_v}'
    if sp.get('full') and len(text) == 1 and KO_SYL_FROM_FULL:       # (옛 대본의 full/idx 는 KO_SYL_FROM_FULL 이 꺼져 있으면 무시)
        fullp = ko_synthesize({'text': sp['full'], 'frame': '이 사람의 한국 이름은', 'voice': sp.get('voice')}, ndir)
        if fullp:
            key = hashlib.sha1(f"{sp['full']}|{sp['idx']}|{KO_SYL_STRETCH}|{KO_SYL_MIN}{vtag}".encode('utf-8')).hexdigest()[:16]
            raw = syllable_from_full(fullp, sp['full'], int(sp['idx']), ndir, key)
            if raw:
                v0, v1 = voiced_span(raw); ln = max(0.05, v1 - v0)
                stretch = max(KO_SYL_STRETCH, min(1.5, KO_SYL_MIN / ln)) if ln * KO_SYL_STRETCH < KO_SYL_MIN else KO_SYL_STRETCH
                final = raw[:-4] + f'_s{int(stretch * 100)}.mp3'
                if not os.path.exists(final):
                    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', raw, '-af', f'atempo={1 / stretch:.4f}', '-c:a', 'libmp3lame', '-b:a', '96k', final], check=True)
                print(f'  ko [{text}] {ln * stretch:.2f}s ← {sp["full"]} 전체 발음의 {int(sp["idx"]) + 1}번째 글자')
                return final
    takes = [f.format(p=frame, t=text) for f in (KO_FRAMES_SYL if len(re.findall(r'[가-힣]', text)) == 1 else KO_FRAMES)]
    final = os.path.join(ndir, 'ko_' + hashlib.sha1(('|'.join(takes) + text + f'|s{KO_SYL_STRETCH}|m{KO_SYL_MIN}|w{1.0 if sp.get("fx") else KO_WORD_STRETCH}|x{sp.get("stretch")}|g06|v2|asr3' + vtag).encode('utf-8')).hexdigest()[:16] + '.mp3')
    if os.path.exists(final):
        return final
    n_syl = max(1, len(re.findall(r'[가-힣]', text)))

    def fetch(takes):
        paths = [os.path.join(ndir, hashlib.sha1((t + '|ko-KR|full' + vtag).encode('utf-8')).hexdigest()[:16] + '.mp3') for t in takes]
        need = [(t, p) for t, p in zip(takes, paths) if not os.path.exists(p)]
        if need:
            res = http_json(f'{PROD}/api/narrate', {'lines': [{'text': t, 'lang': 'ko-KR', 'voice': sp.get('voice', KO_VOICE)} for t, _ in need]}, timeout=240)
            for (t, p), item in zip(need, res.get('items', [])):
                if item.get('url'):
                    download(item['url'], p)
                else:
                    print(f'  한국어 합성 실패: {t} — {item.get("error")}')
        return paths

    def candidates(paths):
        cands = []
        for p in paths:
            if not os.path.exists(p):
                continue
            segs = voiced_segments(p, 0.12)
            if len(segs) < 3:
                print(f'  (한국어 테이크 구간 {len(segs)}개 — 건너뜀) {p}')
                continue
            a, b = segs[1][0], segs[-2][1]                      # 앞말 / 가운데(목표) / 뒷말
            if b - a < 0.1 * n_syl:
                continue
            if n_syl == 1 and onset_prevoiced(p, a, b, text):
                print(f'  (테이크 버림 — {text} 앞에 다른 소리가 붙음, 예: 에서) {os.path.basename(p)}')
                continue
            mid, whole = _pitch_mean(p, a, b), _pitch_mean(p)
            score = abs((mid or 0) - (whole or 0)) if (mid and whole) else 0
            if n_syl == 1:
                score += 60 if b - a < 0.18 else 0               # 한 글자가 너무 짧게 잘린 테이크는 뒤로
                score -= 120 * (b - a)                           # 같은 값이면 길게 읽힌 테이크(0.1s 당 12Hz 어치)를 앞에 — 늘려도 덜 뭉개진다(2026-10-14)
            cands.append((score, p, a, b))
        if len(cands) >= 2:
            # 다른 테이크보다 1.6배 넘게 긴 가운데 토막은 글자가 덧붙은 것(에서·서어 …) — 버린다(2026-10-16, Ed Sheeran 의 서)
            ref = sorted(c[3] - c[2] for c in cands)[len(cands) // 2 if len(cands) >= 3 else 0]
            keep = [c for c in cands if c[3] - c[2] <= 1.6 * ref]
            for c in cands:
                if c not in keep:
                    print(f'  (테이크 버림 — {text} 가 {c[3] - c[2]:.2f}s 로 다른 테이크({ref:.2f}s)보다 너무 길다) {os.path.basename(c[1])}')
            cands = keep
        cands.sort()
        return cands

    def heard_ok(cands):
        """듣기 검사(ASR). 1회·3회 반복 둘 다 틀리게 들리면 버리고, 하나만 틀리면 점수에 +40(음높이 40Hz 어치)만 얹는다 —
        서/써, 린/링 처럼 인식기도 헷갈리는 쌍이 있어 한 번 틀린 것만으로 음높이가 잘 맞는 테이크를 버리면 톤이 튄다(Ed 의 서).
        돌려주는 값: 점수 순 후보 목록. 인식기가 없으면 None(검사 없이 진행)."""
        kept = []
        for c in cands:
            r = asr_check(cut_clip(c[1], c[2], c[3]), text)
            if r is None:
                return None
            ok, heard = r
            tgt = re.sub(r'[^가-힣]', '', text)
            bad = sum(1 for i, h in enumerate(heard) if h != tgt and not (i == 1 and h in (tgt * 2, tgt * 3)))
            if bad >= len(heard):
                print(f'  (테이크 버림 — {text} 가 {"/".join(heard)} 로 들림) {os.path.basename(c[1])}')
                continue
            if bad:
                print(f'  (테이크 감점 — {text} 가 {"/".join(heard)} 로 들림) {os.path.basename(c[1])}')
                _penalized.add(c[1])
            kept.append((c[0] + 40 * bad, c[1], c[2], c[3]))
        kept.sort()
        return kept
    _penalized = set()

    cands = candidates(fetch(takes))
    if cands and n_syl == 1:                                   # 듣기 검사는 낱글자만 — 두 글자 이상은 연음(박예린→바계린) 때문에 인식 결과가 글자와 다른 것이 정상
        good = heard_ok(cands)
        if good is not None and not good:
            print(f'  {text}: 기본 테이크 {len(cands)}개가 전부 듣기 검사에 떨어짐 — 틀 {len(KO_FRAMES_SYL_MORE)}개 더 받는다')
            good = heard_ok(candidates(fetch([f.format(p=frame, t=text) for f in KO_FRAMES_SYL_MORE])))
        elif good and all(c[1] in _penalized for c in good):
            # 남은 테이크가 전부 '한 번은 틀리게 들린' 것뿐 — 깨끗한 테이크를 찾아 틀을 더 받아 합친다(2026-10-23, Whitney 의 휘)
            print(f'  {text}: 통과한 테이크 {len(good)}개가 모두 감점 — 틀 {len(KO_FRAMES_SYL_MORE)}개 더 받아 합친다')
            more = heard_ok(candidates(fetch([f.format(p=frame, t=text) for f in KO_FRAMES_SYL_MORE]))) or []
            good = sorted(good + more)
        if good:
            cands = good
        elif good is not None:
            print(f'  {text}: 듣기 검사를 통과한 테이크가 없음 — 점수 1위를 그대로 쓴다(직접 들어 볼 것)')
    if not cands:
        return None
    score, p, a, b = cands[0]
    cut = cut_clip(p, a, b)
    if n_syl > 1:
        cut = tighten_gaps(cut)                                  # 글자 사이 긴 쉼 → 0.06s (2026-10-16)
    if sp.get('stretch') is not None:
        stretch = float(sp['stretch'])                         # 대본이 정한 길이 배수(뒷면 낱글자 1.0 = 원래대로, 민우님 2026-10-14)
    else:
        stretch = KO_SYL_STRETCH if n_syl == 1 else (1.0 if sp.get('fx') else KO_WORD_STRETCH)   # 한 글자는 길게(2026-10-05), 성/이름 소개의 두 글자도 1.2배(2026-10-13). 결과 이름은 fx 가 따로 느리게
        if n_syl == 1 and (b - a) * stretch < KO_SYL_MIN:
            stretch = min(2.0, KO_SYL_MIN / (b - a))           # 그래도 KO_SYL_MIN 이 안 되면 더 늘린다(최대 2배 — atempo 는 0.5 아래로 못 간다)
    if stretch != 1.0:
        slow = cut[:-4] + f'_s{int(stretch * 100)}.mp3'
        if not os.path.exists(slow):
            subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', cut, '-af', f'atempo={1 / stretch:.4f}', '-c:a', 'libmp3lame', '-b:a', '96k', slow], check=True)
        cut = slow
    shutil.copyfile(cut, final)
    print(f'  ko [{text}] {(b - a) * stretch:.2f}s 톤차 {score:.0f}Hz ← {os.path.basename(p)}')
    return final


SERVER_V = 1


def probe_engine():
    """서버의 나레이션 엔진(google | elevenlabs)과 API 버전을 미리 알아 둔다 — 대본 문구가 엔진에 따라 다르다."""
    global ENGINE, SERVER_V
    if TOKEN:
        try:
            r = http_json(f'{PROD}/api/narrate', {'lines': []}, timeout=60)
            ENGINE, SERVER_V = r.get('engine', 'google'), r.get('v', 1)
        except Exception:
            pass
    return ENGINE


def fetch_narration(lines, tempo=1.0, takes=1, tempo_by=None):
    """{id: 문장 | {text,lang,voice} | [세그먼트, …]} → {id: {'parts': [(path, 초, v0, v1)…], 'dur': 초}}.
    토큰이 없거나 실패하면 글자 수로 어림한 무음 mp3. 영어 클립은 tempo 배로 빠르게(음높이 유지)."""
    global ENGINE
    tag, ver = 'local', 1
    if TOKEN:
        try:
            probe = http_json(f'{PROD}/api/narrate', {'lines': []}, timeout=60)
            tag, ver = probe.get('tag', 'local'), probe.get('v', 1)
            ENGINE = probe.get('engine', 'google')
        except Exception as e:
            print(f'  나레이션 서버 확인 실패: {type(e).__name__}: {e}')
    ndir = os.path.join(AUDIO_DIR, 'narr', tag); os.makedirs(ndir, exist_ok=True)

    segs = []                                     # (id, idx, spec, path)
    en_jobs = []                                  # 영어 조각 → 테이크 선택 대상
    for k, spec in lines.items():
        parts = spec if isinstance(spec, list) else [spec]
        ctxs = en_context(spec) if (ENGINE == 'elevenlabs' and TOKEN and isinstance(spec, list) and len(parts) > 1) else None
        for i, sp in enumerate(parts):
            sp = sp if isinstance(sp, dict) else {'text': sp}
            env = EN_VOICES.get(EN_VOICE.lower(), EN_VOICE)                 # 이름 또는 voice ID
            if env and ENGINE == 'elevenlabs' and not str(sp.get('lang', '')).startswith('ko') and not sp.get('audio') and not sp.get('voice'):
                sp = dict(sp, voice=env)
            if ctxs and not str(sp.get('lang', '')).startswith('ko') and not sp.get('audio'):
                nx = None if (_SENT_END.search(sp['text']) or sp.get('pause') is not None) else (sp.get('next') or ctxs[i][1] or None)   # 문장이 끝나는 조각엔 뒤 문맥을 주지 않는다 — 안 그러면 끝음이 올라간다. 뜸(pause) 조각도: 뒤 문맥(로마자 이름)을 주면 TTS 가 그 첫소리를 내다 잘린다(2026-10-17)
                sp = dict(sp, prev=sp.get('prev') or ctxs[i][0] or None, next=nx)
            if sp.get('audio'):
                # 대본에 소리 파일을 직접 지정한 줄(다른 TTS 나 녹음) — 44.1kHz mp3 로 맞춰 둔다
                src = sp['audio']
                conv = os.path.join(ndir, 'ext_' + hashlib.sha1((src + str(os.path.getmtime(src))).encode()).hexdigest()[:12] + '.mp3')
                if not os.path.exists(conv):
                    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', src, '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '128k', conv], check=True)
                segs.append((k, i, dict(sp, text=sp.get('text', '')), conv)); continue
            if str(sp.get('lang', '')).startswith('ko') and ENGINE == 'elevenlabs' and TOKEN and not sp.get('frame') and sp.get('prev'):
                sp = dict(sp, frame=str(sp['prev']).rstrip(', '))     # 옛 대본(prev/next) → 문장 틀
            if sp.get('frame') and ENGINE == 'elevenlabs' and TOKEN:
                # 한국어: 문장 전체를 읽힌 뒤 가운데만 잘라 쓴다(ko_synthesize)
                try:
                    p = ko_synthesize(sp, ndir)
                except Exception as e:
                    print(f'  한국어 합성 오류 [{k}] {sp["text"]}: {type(e).__name__}: {e}'); p = None
                if p:
                    segs.append((k, i, sp, p)); continue
                print(f'  (한국어 문장 틀 실패 → 글자만 합성) [{k}] {sp["text"]}')
            extra = '' if not (sp.get('lang') or sp.get('prompt') or sp.get('voice')) else f"|{sp.get('lang','')}|{sp.get('voice','')}|{sp.get('prompt','')}"
            if sp.get('mood'):
                extra += f"|mood={sp['mood']}"
            if sp.get('prev') or sp.get('next'):
                extra += f"|{sp.get('prev','')}|{sp.get('next','')}"
            h = hashlib.sha1((sp['text'] + extra).encode('utf-8')).hexdigest()[:16]
            segs.append((k, i, sp, os.path.join(ndir, f'{h}.mp3')))
            if takes > 1 and ENGINE == 'elevenlabs' and TOKEN and not str(sp.get('lang', '')).startswith('ko') and not sp.get('audio'):
                en_jobs.append((sp, os.path.join(ndir, f'{h}.mp3')))
    if en_jobs:
        en_best_takes(en_jobs, ndir, takes)
    missing = [x for x in segs if not os.path.exists(x[3])]
    if missing and TOKEN:
        send = [x for x in missing if ver >= 2 or not x[2].get('lang')]
        if len(send) < len(missing):
            print('  (운영 서버가 아직 구버전 — 한국어 문장은 무음으로 대체)')
        for chunk in [send[i:i + 30] for i in range(0, len(send), 30)]:
            try:
                res = http_json(f'{PROD}/api/narrate', {'lines': [x[2] if ver >= 2 else x[2]['text'] for x in chunk]}, timeout=240)
                for x, item in zip(chunk, res.get('items', [])):
                    if item.get('url'):
                        download(item['url'], x[3])
                    else:
                        print(f'  나레이션 실패 [{x[0]}]: {item.get("error")}')
            except Exception as e:
                print(f'  나레이션 서버 오류: {type(e).__name__}: {e}')
    out = {}
    for k, i, sp, path in segs:
        if not os.path.exists(path):
            text = sp['text']
            est = 0.5 + 0.7 * len(re.findall(r'[가-힣]', text)) if sp.get('lang', '').startswith('ko') else 0.35 + 0.062 * len(text)
            path = os.path.join(ndir, f'silent_{h_of(text)}.mp3')
            if not os.path.exists(path):
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-f', 'lavfi', '-i', 'anullsrc=r=44100:cl=mono',
                                '-t', f'{est:.2f}', '-c:a', 'libmp3lame', '-b:a', '64k', path], check=True)
            print(f'  (무음 대체 {est:.1f}s) [{k}] {text[:60]}')
        elif (tempo_by or {}).get(k, tempo) != 1.0 and not sp.get('lang', '').startswith('ko'):
            tp = (tempo_by or {}).get(k, tempo)                       # 장면별 배속(예: input 만 1.1)
            fast = path[:-4] + f'_x{int(round(tp * 100))}.mp3'
            if not os.path.exists(fast):
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-af', f'atempo={tp:.3f}', '-c:a', 'libmp3lame', '-b:a', '96k', fast], check=True)
            path = fast
        if os.path.exists(path) and not sp.get('lang', '').startswith('ko') and not sp.get('audio'):
            path = trim_tail_blip(path, f' [{k}] {sp["text"][:40]}', sp['text'])  # "…" 조각 끝 잡소리 제거 (2026-10-16)
        v0, v1 = voiced_span(path)
        out.setdefault(k, {'parts': []})['parts'].append((path, dur(path), v0, v1))
    if KO_MATCH and TOKEN:
        ko_match_all(out, lines, ndir)
    for k, v in out.items():
        v['gaps'] = part_gaps(lines[k]) if len(v['parts']) > 1 else []
        v['dur'] = sum(p[1] for p in v['parts']) + sum(v['gaps'])
        v['v0'] = v['parts'][0][2]
    return out


def _loudness(path, v0, v1):
    """소리 나는 구간의 RMS(상위 25% 프레임) — 조각끼리 크기를 맞추는 기준."""
    try:
        import numpy as np
        env, hop = _rms_env(path)
        seg = env[int(v0 / hop):max(int(v0 / hop) + 1, int(v1 / hop))]
        return float(np.percentile(seg, 75)) if len(seg) else None
    except Exception:
        return None


def ko_match_all(out, lines, ndir):
    """한국어 조각이 영어 문장 속에 끼어 있을 때 톤이 뚝 떨어진다(한국어 문장 틀에서 잘라 낸 소리는 음높이가 낮고 작다).
    같은 장면의 앞뒤 영어 조각의 중앙 음높이·크기에 맞춰 rubberband 로 음높이를, volume 으로 크기를 바꾼다(2026-10-13)."""
    cache = {}
    def stats(path, v0, v1):
        if path not in cache:
            cache[path] = (_pitch_mean(path, v0, v1), _loudness(path, v0, v1))
        return cache[path]
    for k, v in out.items():
        spec = lines[k]
        parts = spec if isinstance(spec, list) else [spec]
        is_ko = [isinstance(sp, dict) and str(sp.get('lang', '')).startswith('ko') for sp in parts]
        if not any(is_ko) or all(is_ko):
            continue
        for i, (path, dd, v0, v1) in enumerate(v['parts']):
            if not is_ko[i]:
                continue
            ref = [j for j in (i - 1, i + 1) if 0 <= j < len(parts) and not is_ko[j]]
            if not ref:
                ref = [j for j in range(len(parts)) if not is_ko[j]]
            f_ref, g_ref = [], []
            for j in ref:
                pj, _, vj0, vj1 = v['parts'][j]
                f, g = stats(pj, vj0, vj1)
                if f: f_ref.append(f)
                if g: g_ref.append(g)
            f_ko, g_ko = stats(path, v0, v1)
            if not f_ref or not f_ko or not g_ref or not g_ko:
                continue
            pr = max(KO_MATCH_PITCH[0], min(KO_MATCH_PITCH[1], (sum(f_ref) / len(f_ref)) / f_ko))
            gn = max(KO_MATCH_GAIN[0], min(KO_MATCH_GAIN[1], (sum(g_ref) / len(g_ref)) / g_ko))
            if abs(pr - 1) < 0.02 and abs(gn - 1) < 0.05:
                continue
            outp = path[:-4] + f'_m{int(round(pr * 100))}_{int(round(gn * 100))}.mp3'
            if not os.path.exists(outp):
                af = (f'rubberband=pitch={pr:.3f}:pitchq=quality,' if abs(pr - 1) >= 0.02 else '') + f'volume={gn:.3f}'
                subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-af', af, '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', outp], check=True)
            nv0, nv1 = voiced_span(outp)
            v['parts'][i] = (outp, dur(outp), nv0, nv1)
            print(f'  ko-match [{k}] {parts[i]["text"]}: 음높이 {f_ko:.0f}→{sum(f_ref) / len(f_ref):.0f}Hz (×{pr:.2f}) 크기 ×{gn:.2f}')


def voiced_segments(path, min_gap=0.12):
    """소리 구간 목록 [(시작, 끝)] — 천천히 읽은 음절들을 나눈다."""
    out = subprocess.run(['ffmpeg', '-v', 'info', '-i', path, '-af', f'silencedetect=n=-36dB:d={min_gap}', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr
    total = dur(path)
    starts = [float(x) for x in re.findall(r'silence_start: ([0-9.]+)', out)]
    ends = [float(x) for x in re.findall(r'silence_end: ([0-9.]+)', out)]
    # 무음 구간들 사이가 소리 구간
    sil = sorted(zip(starts, ends + [total] * (len(starts) - len(ends))))
    segs, cur = [], 0.0
    for a, b in sil:
        if a - cur > 0.08:
            segs.append((cur, a))
        cur = b
    if total - cur > 0.08:
        segs.append((cur, total))
    return segs


def respace(path, segs, gap=0.42, lead=0.25, pad=0.06):
    """소리 구간들만 잘라 일정한 쉼으로 다시 이어 붙인 mp3 와 새 구간 목록을 돌려준다."""
    out = path[:-4] + f'_sp{int(gap * 100)}.mp3'
    parts, filt, t = [], [], lead
    new_segs = []
    for i, (a, b) in enumerate(segs):
        a2, b2 = max(0, a - pad), b + pad
        filt.append(f'[0:a]atrim={a2:.3f}:{b2:.3f},asetpts=PTS-STARTPTS[s{i}]')
        filt.append(f'aevalsrc=0:d={(lead if i == 0 else gap):.3f}:s=44100[g{i}]')
        parts += [f'[g{i}]', f'[s{i}]']
        new_segs.append((t + pad, t + pad + (b - a))); t += (b2 - a2) + (0 if i else 0)
        t += gap if i < len(segs) - 1 else 0
    filt.append(f'aevalsrc=0:d=0.3:s=44100[tail]'); parts.append('[tail]')
    filt.append(''.join(parts) + f'concat=n={len(parts)}:v=0:a=1[out]')
    subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-filter_complex', ';'.join(filt), '-map', '[out]',
                    '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', out], check=True)
    # 실제로 다시 재서 정확한 구간을 쓴다
    segs2 = voiced_segments(out)
    return out, (segs2 if len(segs2) == len(segs) else new_segs)


_CHO = 'ㄱㄲㄴㄷㄸㄹㅁㅂㅃㅅㅆㅇㅈㅉㅊㅋㅌㅍㅎ'
_NOISY_ONSET = set('ㅅㅆㅈㅉㅊㅋㅌㅍㅎ')


def onset_prevoiced(path, a, b, syl):
    """한 글자 토막 [a,b] 가 글자의 첫소리로 시작하는지 본다(2026-10-16). 첫소리가 ㅅ·ㅈ·ㅊ·ㅎ 같은 마찰·거센소리면 토막은
    잡음(영교차 많음)으로 시작해야 한다 — 그 앞에 모음 같은 유성음이 45ms 넘게 붙어 있으면 TTS 가 '에서' 처럼 글자를 덧붙여 읽은 것.
    (Ed Sheeran 의 성 '서' 가 '성은 — 서 — 라고 읽어요' 틀에서 '에서' 로 읽혔다.) 유성 첫소리(ㄴ·ㅁ·ㄹ·ㅇ·ㄱ·ㄷ·ㅂ)는 판단하지 않는다."""
    ch = [c for c in syl if '가' <= c <= '힣']
    if not ch:
        return False
    cho = _CHO[(ord(ch[0]) - 0xAC00) // 588]
    if cho not in _NOISY_ONSET:
        return False
    try:
        import numpy as np
        raw = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-f', 'f32le', '-ac', '1', '-ar', '22050', '-'], capture_output=True).stdout
        x = np.frombuffer(raw, dtype=np.float32); sr = 22050
        voiced_run = 0
        for t in np.arange(a, min(b, a + 0.25), 0.015):
            s = x[int(t * sr):int((t + 0.015) * sr)]
            if len(s) < 10:
                break
            rms = 20 * np.log10(np.sqrt(np.mean(s ** 2)) + 1e-9)
            zc = np.mean(np.abs(np.diff(np.sign(s)))) / 2 * sr
            if rms > -45 and zc >= 4000:
                return False                                   # 잡음(첫소리)에 닿았다 — 그 앞 유성음이 짧으면 정상
            if rms > -40 and zc < 4000:
                voiced_run += 1
                if voiced_run >= 3:                            # 45ms 넘는 유성음이 첫소리보다 먼저
                    return True
    except Exception:
        return False
    return False


def trim_tail_blip(path, tag='', text=''):
    """말줄임표("…")로 끝나는 영어 조각 끝에 붙는 잡소리를 잘라 낸다(2026-10-16, Chris Martin·Ed Sheeran 의 "…name is…" 뒤
    0.2초 쉬고 0.1~0.2초짜리 말소리 크기의 소리가 붙어 있어 이어지는 한국 이름이 '문, 문근우' 처럼 더듬는 것으로 들렸다 —
    TTS 가 말줄임표 뒤를 이어 말하려다 만 소리). 마지막 소리 구간이 짧고(<0.25s) 그 앞에 0.15s 이상 쉼이 있고 본문보다 훨씬
    짧으면 본문 끝에서 자른다. 말줄임표가 아닌 조각에는 손대지 않는다 — "…the last name, and" 의 'and' 처럼 쉼 뒤의 짧은
    진짜 낱말이 잘린다(Ed Sheeran 에서 겪음). 해당 없으면 원본 경로 그대로."""
    if not re.search(r'(…|\.\.\.)\s*$', text or ''):
        return path
    segs = voiced_segments(path, 0.12)
    if len(segs) < 2:
        return path
    (pa, pb), (la, lb) = segs[-2], segs[-1]
    if not (lb - la < 0.25 and la - pb >= 0.15 and (lb - la) < 0.35 * (pb - pa)):
        return path
    out = path[:-4] + '_ct.mp3'
    if not os.path.exists(out):
        end = pb + 0.10
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-af',
                        f'atrim=0:{end:.3f},asetpts=PTS-STARTPTS,afade=t=out:st={end - 0.06:.3f}:d=0.06',
                        '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', out], check=True)
    print(f'  (끝 잡소리 {lb - la:.2f}s 잘라 냄{tag}) {os.path.basename(path)}')
    return out


def tighten_gaps(path, max_gap=0.08, keep=0.06):
    """클립 안의 쉼이 max_gap 보다 길면 keep 으로 줄인다(2026-10-16). 문장 틀 "— 문근우 —" 로 읽히면 글자 사이를
    0.1s 넘게 띄어 '문, 근우' 처럼 들린다 — 자연스러운 이름 발음의 폐쇄음 길이(0.06s 안팎)로 당긴다. 쉼이 없으면 원본 그대로."""
    out = subprocess.run(['ffmpeg', '-v', 'info', '-i', path, '-af', f'silencedetect=n=-36dB:d={max_gap}', '-f', 'null', '-'],
                         capture_output=True, text=True).stderr
    total = dur(path)
    starts = [float(x) for x in re.findall(r'silence_start: ([0-9.]+)', out)]
    ends = [float(x) for x in re.findall(r'silence_end: ([0-9.]+)', out)]
    sil = [(a, b) for a, b in zip(starts, ends) if a > 0.03 and b < total - 0.12]      # 앞뒤 여백은 두고 안쪽 쉼만(끝의 mp3 패딩은 silence_end 로 잡히므로 제외)
    if not sil:
        return path
    res = path[:-4] + f'_g{int(keep * 100)}.mp3'
    if not os.path.exists(res):
        half = keep / 2
        pieces, cur = [], 0.0
        for a, b in sil:
            pieces.append((cur, a + half)); cur = b - half
        pieces.append((cur, total))
        filt = ';'.join(f'[0:a]atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS[p{i}]' for i, (a, b) in enumerate(pieces))
        filt += ';' + ''.join(f'[p{i}]' for i in range(len(pieces))) + f'concat=n={len(pieces)}:v=0:a=1[out]'
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-filter_complex', filt, '-map', '[out]',
                        '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', res], check=True)
    print(f'  (글자 사이 쉼 {", ".join(f"{b - a:.2f}" for a, b in sil)}s → {keep:.2f}s) {os.path.basename(path)}')
    return res


def cut_clip(path, a, b, pre=0.05, post=0.12):
    """클립에서 [a,b] 소리 구간만 잘라 짧은 mp3 로(앞뒤 여유 포함)."""
    out = path[:-4] + f'_cut{int(a * 100):04d}.mp3'
    if not os.path.exists(out):
        subprocess.run(['ffmpeg', '-y', '-loglevel', 'error', '-i', path, '-af',
                        f'atrim={max(0, a - pre):.3f}:{b + post:.3f},asetpts=PTS-STARTPTS,afade=t=out:st={(b - max(0, a - pre)) + post - 0.06:.3f}:d=0.06',
                        '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', out], check=True)
    return out


def join_clips(paths, gap=0.42, lead=0.25):
    """클립들의 소리 구간만 잘라 일정한 쉼으로 이어 붙인다 → (파일, [(시작,끝)…])."""
    out = os.path.join(os.path.dirname(paths[0]), 'join_' + hashlib.sha1('|'.join(paths).encode()).hexdigest()[:12] + '.mp3')
    filt, parts, segs, t = [], [], [], lead
    for i, p in enumerate(paths):
        v0, v1 = voiced_span(p)
        a, b = max(0, v0 - 0.04), v1 + 0.08
        filt.append(f'[{i}:a]aformat=sample_rates=44100:channel_layouts=mono,atrim={a:.3f}:{b:.3f},asetpts=PTS-STARTPTS[s{i}]')
        filt.append(f'aevalsrc=0:d={(lead if i == 0 else gap):.3f}:s=44100[g{i}]')
        parts += [f'[g{i}]', f'[s{i}]']
        segs.append((t + 0.04, t + 0.04 + (v1 - v0))); t += (b - a) + (gap if i < len(paths) - 1 else 0)
    filt.append('aevalsrc=0:d=0.3:s=44100[tail]'); parts.append('[tail]')
    filt.append(''.join(parts) + f'concat=n={len(parts)}:v=0:a=1[out]')
    cmd = ['ffmpeg', '-y', '-loglevel', 'error']
    for p in paths:
        cmd += ['-i', p]
    cmd += ['-filter_complex', ';'.join(filt), '-map', '[out]', '-ar', '44100', '-c:a', 'libmp3lame', '-b:a', '96k', out]
    subprocess.run(cmd, check=True)
    segs2 = voiced_segments(out)
    return out, (segs2 if len(segs2) == len(paths) else segs)


def h_of(s):
    return hashlib.sha1(s.encode('utf-8')).hexdigest()[:10]


# ───────────────────────────── 대본
def romanize_text(text, d):
    """나레이션용: 한글은 로마자로(영어 TTS 가 읽을 수 있게), 한자 괄호는 뺀다."""
    from pronounce_guide import romanize_syllable
    rom = {}
    for s in d.get('syllables') or []:
        rom[s['ch']] = s['rom']
    for h in d.get('hanja_lines') or []:
        rom.setdefault(h['syl'], h['rom'].capitalize())
    text = _CJK_PAREN.sub('', text)

    def rep(m):
        w = m.group(0)
        parts = [rom.get(ch) or romanize_syllable(ch).capitalize() for ch in w]
        return '-'.join(parts)
    return _HANGUL.sub(rep, text)


def sentences(text):
    # 문장 끝의 따옴표("…glass.")도 문장 경계로 본다
    return [s.strip() for s in re.findall(r'[^.!?]*[.!?]+["\u201d\u2019]?', text or '') if s.strip()]


GLOSS_PRIMARY = {}                      # 한자 → 대표 뜻을 손으로 정해야 하는 소수의 예외 {'範': 'a model'}


def primary_gloss(gloss, hanja=None):
    """한자 뜻 사전 값은 'broad, boundless,' 처럼 동의어 나열이다. 눈으로 보는 카드엔 괜찮지만 소리로는
    끝맺음 없이 끊겨 들린다(2026-10-07). 영상에서는 **대표 뜻 하나**만 읽는다 — 사전의 첫 번째 뜻."""
    if hanja and hanja in GLOSS_PRIMARY:
        return GLOSS_PRIMARY[hanja]
    words = [w.strip() for w in str(gloss or '').split(',') if w.strip()]
    words = [w for w in words if not _HANGUL.search(w)]
    return words[0] if words else str(gloss or '').strip(' ,')


def _sentence(t):
    """읽을 문장의 모양을 보장한다: 첫 글자 대문자, 끝에 마침표(이미 .!? 로 끝나면 그대로), 겹친 공백 정리."""
    t = re.sub(r'\s+', ' ', t or '').strip()
    if not t:
        return t
    t = t[0].upper() + t[1:]
    return t if re.search(r'[.!?]["\'\u201d\u2019]?$', t) else t + '.'


_VERBS = set("""is are was were be been has have had does do did can could will would may might should must
come meet give bring make leave stay shine sparkle carry join suggest evoke hold lend signal become blend sit keep add get put
speak sing mean stand fit wear look seem live grow glow convey capture combine unite invite lean settle rest pull push gather
glide bounce brim travel cross chime recall read flow bloom carry became grew rose surged turned remained run""".split())   # 명사로도 흔한 말(sound·feel·ring·name·balance·picture·match·echo·place·call·mark)은 뺐다 — "a warm sound" 를 동사로 오인했다(Trevor)


def _has_verb(t):
    """문장에 동사가 있어 보이는가(어림). 없으면 읽지 않는다 — 동사 없는 조각을 소리로 들으면 바로 티가 난다.
    "it's"·be동사·조동사 → 있음. 동사 목록(3인칭 -s 포함) → 있음(단, 관사·전치사 뒤의 명사형 "a picture"·"of sounds" 는 제외).
    "it/name/this/that/which + …s" 꼴도 동사로 본다("it glides", "the name sparkles")."""
    low = re.split(r'\b(?:that|which|who)\b', (t or '').lower())[0]   # 관계절("a name that feels tender") 속 동사는 본동사가 아니다(Coral)
    if re.search(r"\bit['\u2019]s\b|\b(is|are|was|were|has|have|had|can|could|will|would|may|might|does|do|did|should|must)\b", low):
        return True
    w = re.findall(r"[a-z']+", low)
    for i, x in enumerate(w):
        prev = w[i - 1] if i else ''
        stems = {x}
        if x.endswith('ies'): stems.add(x[:-3] + 'y')
        if x.endswith('es'): stems.add(x[:-2])
        if x.endswith('s'): stems.add(x[:-1])
        if (stems & _VERBS) and prev not in ('a', 'an', 'the', 'of', 'and', 'its', 'their', 'with', 'in', 'to', 'very', 'own'):
            return True
        if x.endswith('s') and prev in ('it', 'name', 'this', 'that', 'which', 'one'):
            return True
    return False


def _closing_from_dash(last, dirty):
    """대시가 있는 마지막 문장에서 읽을 완전한 문장 하나. 못 만들면 None.
    · "wisdom and radiance for a trendy impression" → "Wisdom and radiance come together for a trendy impression."
    · "a confident, trendy impression" / "a soft, modern feel" → "All in all, it leaves a confident, trendy impression."
    · 그 밖의 꼬리(명사구인지 알 수 없음)는 읽지 않고, 대시 앞쪽이 4~24단어의 깨끗한 문장이면 그것을 읽는다
      (Cardi B: "The name sparkles from its very sound; just calling it becomes a cheer of "shine on!"")."""
    if last.count('\u2014') >= 2 and last.count('\u2014') % 2 == 0:            # "… names — drawn from nature's winds — are loved for." 삽입구는 쉼표로(Harmony)
        flat = re.sub(r'\s*\u2014\s*', ', ', last).strip()
        return flat if (not dirty(flat) and 4 <= len(flat.split()) <= 26 and _has_verb(flat)) else None
    head, _, tail = last.rpartition('\u2014')
    head = head.strip().rstrip(' ;,:')
    tail = re.sub(r'\s*\([^)]*\)\s*$', '', tail.strip().rstrip('.').strip()).rstrip('.').strip()   # 끝의 괄호 보충("… impression (also familiar to coders …)")은 뗀다(이백준)
    if tail and not dirty(tail):
        m2 = re.match(r'(.+?) for (an? .+ (?:impression|feel|air|touch)(?: with [^,]+)?)$', tail)
        if m2:
            if re.fullmatch(r"[A-Za-z\-]+ and [A-Za-z\-]+", m2.group(1)):                # "wisdom and radiance" 처럼 명사 둘일 때만 주어로
                return f'{m2.group(1)} come together for {m2.group(2)}.'
            return f'All in all, it leaves {m2.group(2)}.'                         # "Two favorites uniting for …" 처럼 모양을 모르는 앞부분은 버린다
        if re.match(r"an? [a-z][a-z,' \-]* (impression|feel|air|touch|ring)( with [^,]+)?(, [a-z][^.]*)?$", tail):   # 뒤에 ", two characters of ability side by side" 같은 동격구가 붙어도 된다(한재준)
            return f'All in all, it leaves {tail}.'
        if re.match(r"an? [a-z][a-z,'\u2019 \-]*\bname$", tail):                                   # "… — a spirited, dependable name" (Dallas 대건) → 문장으로
            return f"All in all, it's {tail}."
    if head and not dirty(head) and 4 <= len(head.split()) <= 24:
        if _has_verb(head):
            return head
        if re.match(r"An? [a-z][a-z,'\u2019 \-]*\bname$", head):                      # "A warm, classic boy's name — …" → 문장으로(정재승)
            return f"All in all, it's {head[0].lower()}{head[1:]}."
    return None


def meaning_tail(text, ms=None, given=None, given_rom=None):
    """뒷면 설명문(meaning_en)에서 영상 뒷면 끝에 읽을 두 문장(민우님 2026-10-17): 글자별 뜻을 말한 뒤
    ① 그림 문장 "It pictures someone wise who stands tall like a mountain." ② 문단 마지막의 분위기 문장
    ("Wisdom and height meet in a polished, quintessentially modern name."). 가운데의 유행·친척 이름·유명인 문장은 읽지 않는다.
    설명문 판이 여러 가지라(옛 판: "It's a boy's name meaning …", 끝이 "… — a confident, trendy impression."·친척 이름·한글 섞임)
    읽을 문장은 다듬고, 형광펜은 원문 문장(hl)에 긋는다. 돌려주는 값: [{'text': 읽을 문장, 'hl': 원문 문장 또는 None}, …]."""
    text = re.sub(r'\s+', ' ', text or '').strip()
    if not text:
        return []
    sents = [x.strip() for x in re.split(r'(?<=[.!?]["\u201d\u2019])\s+(?=[A-Z0-9가-힣])|(?<=[.!?])\s+(?=[A-Z0-9가-힣])', text) if x.strip()]   # 문장 끝 + 공백 + 대문자에서만 나눈다("shine on!" — 처럼 따옴표 안 느낌표는 안 나눔)
    sents = [x for x in sents if re.search(r'[A-Za-z]', x)]
    dirty = lambda x: bool(re.search(r'[가-힣]|\bas in\b|K-pop|\bfans\b|\bcharts?\b', x))   # 한글·친척 이름·유명인·유행 얘기가 섞인 문장
    out = []
    # ① 그림 문장
    pic = None
    for x in sents[1:]:
        if re.match(r'It (pictures|paints|evokes|suggests|describes|carries|holds|captures|conveys|portrays)\b', x) and not dirty(x):
            pic = {'text': re.sub(r'\s*\u2014\s*', ', ', x), 'hl': x}; break
        m = re.match(r"It[\u2019']s an? (?:boy|girl|much-loved|popular)[\u2019']?s? ?name meaning (.+)$", x)
        if m and not dirty(x):
            pic = {'text': 'It pictures ' + m.group(1), 'hl': x}; break
    if not pic and ms:
        ms_ = ms.strip().rstrip('.')
        ms_ = ms_[0].lower() + ms_[1:]
        hl_ = next((x for x in sents if ms_.lower()[:25] in x.lower()), None)
        mn = re.match(r'(.+?) in native Korean$', ms_)
        if mn:                                                                   # "To be lovely in native Korean" → It means "to be lovely" in native Korean. (Cora)
            core = re.sub(r'\s*\u2014\s*', ', ', mn.group(1)).strip()
            core = f'\u201c{core}\u201d' if core.startswith('to ') else core
            pic = {'text': f'It means {core} in native Korean.', 'hl': hl_}
        elif re.match(r'an? [a-z\-]* ?name (of|with) ', ms_):                     # "A name of clear crystal and jade radiance" → It's a name of … (Elissa·Madalyn)
            pic = {'text': f"It's {ms_}.", 'hl': hl_}
        elif re.match(r'(someone|a |an |the |people |one )', ms_):
            pic = {'text': f'It pictures {ms_}.', 'hl': hl_}
        else:                                                                    # 형용사구·동사구("Bright and kind") 는 "It pictures" 뒤에 못 붙는다
            pic = {'text': f'It means {ms_}.', 'hl': hl_}
        pic['text'] = re.sub(r'\s*\u2014\s*', ', ', pic['text'])
    # ① 은 읽지 않는다(민우님 2026-10-18): 한 줄 뜻은 앞면 meaning 장면에서 이미 말했다. 마지막 분위기 문장이
    #    하나도 안 나올 때만(설명문이 한글·유행 얘기로 끝나는 옛 판) 그림 문장으로 대신한다.
    # ② 마지막 분위기 문장 — 반드시 **완전한 문장**이어야 한다(민우님 2026-10-21: 문법 오류 절대 금지).
    #    대시 뒤 꼬리("… — sound and sense as one, with a …")는 대개 동사 없는 명사구라 "All in all, " 만 붙여 읽으면 문장이 안 된다
    #    (Cardi B 안빛나). 모양을 아는 꼬리만 정해진 틀에 넣고, 모르는 모양이면 대시 앞쪽(문장일 때)을 쓰고, 그것도 안 되면 그림 문장(①)으로.
    # 마지막 문장이 못 쓰는 것(한글·유행 얘기·동사 없는 조각)이면 그 앞 문장들을 거꾸로 본다(2026-10-23, Sophia 안수아:
    # 끝 문장 "As "-a" endings surged …, 수아 became …" 대신 "With no final consonants, it flows softly — …" 를 읽는다).
    # 첫 문장(한자 풀이)과 그림 문장은 제외.
    for last in ([] if len(sents) < 2 else ([sents[-1]] if len(sents) == 2 else list(reversed(sents[2:])))):
        if last != sents[-1] and re.search(r'\brecalls?\b|\bsinger\b|\bactor\b|\bfamous\b|\balso\b|\bnamesake\b', last):
            continue                                                                   # 앞 문장으로 올라갈 때 유명인·인물 언급 문장은 건너뛴다(Austin·Johan·Dallas)
        if dirty(last) or ('\u2014' in last and (len(last.split()) > 20 or re.search(r'impression[.!]?$', last))):
            spoken = _closing_from_dash(last, dirty) if '\u2014' in last else None
        elif '\u2014' in last:
            head, _, tail = last.rpartition('\u2014')
            tail_ = tail.strip().rstrip('.')
            if re.match(r"an? [a-z][a-z,' \-]* (impression|feel|air|touch|ring)$", tail_) and _has_verb(head):
                spoken = re.sub(r'\s*\u2014\s*', ', ', head.strip().rstrip(' ,;')) + f', leaving {tail_}.'   # "… leads — a soft, warm impression" → "… leads, leaving a soft, warm impression."
            elif _has_verb(tail_) and _has_verb(head) and not re.match(r'(an?|the|its|their) ', tail_):
                spoken = re.sub(r'\s*\u2014\s*', ', ', head.strip().rstrip(' ,;')) + '. ' + tail_[0].upper() + tail_[1:] + '.'   # 대시 양쪽이 다 절이면 두 문장으로 — 쉼표로 이으면 무종지문(Sloane)
            else:
                spoken = re.sub(r'\s*\u2014\s*', ', ', last)                   # 짧은 문장의 대시는 쉼표로(TTS 가 대시 뒤에서 어색하게 끊는다)
        else:
            spoken = last
        if spoken and not _has_verb(spoken):
            m3 = re.match(r"An? ([a-z, \-]*?\bname) (with|of|full of|that|which) (.+?)\.?$", spoken.strip())   # "A name with dependable, traditional gravity." (Gustavo·Keith·Kyle) / "A cozy, timeless name that feels genuinely tender." (Coral)
            m4 = re.match(r"([A-Z][a-z\-]+ and [a-z\-]+) in easy balance(?:,? (an? .+?))?\.?$", spoken.strip())   # "Wisdom and starlight in easy balance(, a modern name)." (Addie·Cash)
            m5 = re.match(r"An? ([a-z][a-z,'\u2019 \-]*\bname)\.?$", spoken.strip())   # "A tender, distinctive name." (Olivia 오온비) → 문장으로
            if m5 and (len(m5.group(1).split()) > 5 or any(w.endswith('s') and not w.endswith(('\u2019s', "'s")) for w in m5.group(1).split()[:-1])):
                m5 = None                                                                   # "A pure, serene feel runs through the whole name." 처럼 동사가 숨은 문장은 건드리지 않는다(Christiana)
            _an = lambda ph: ('an ' if ph[:1].lower() in 'aeiou' else 'a ') + ph           # 관사 일치: "an open, confident name"(Cameron), "an intelligent, tidy name"(Nasir)
            m6 = re.match(r"([A-Z][a-z\-]+ and [a-z\-]+) in (an? [a-z][a-z,'\u2019 \-]*\bname)\.?$", spoken.strip())   # "Brightness and virtue in a clever, dependable name." (Austin·Johan) → "… meet in …"
            if m3:
                spoken = f"All in all, it's {_an(m3.group(1))} {m3.group(2)} {m3.group(3)}."
            elif m5:
                spoken = f"All in all, it's {_an(m5.group(1))}."
            elif m6:
                spoken = f"{m6.group(1)} meet in {m6.group(2)}."
            elif m4:
                spoken = f"{m4.group(1)} sit in easy balance" + (f" in {m4.group(2)}." if m4.group(2) else '.')
            else:
                spoken = None                                                      # 그 밖의 동사 없는 조각("Flowing with no final consonants, refined and graceful.")은 읽지 않고 ①로
        if spoken and len(spoken.split()) >= 4:
            out.append({'text': _sentence(spoken), 'hl': last})
            break
    if not out and pic:
        out.append(pic)
    return out


def surname_line(d):
    """성씨 뒤에 붙일 한 문장(주어 'The last name 고' 뒤). 없으면 None.
    2026-10-12 규칙(민우님): 한자 뜻 → 같은 성의 유명인(본명 확인된 사람만) → 1~3위만 순위. data/surname_notes.py."""
    sn = d.get('surname')
    if not sn:
        return None
    try:
        from surname_notes import spoken_line
        parts = spoken_line(sn)
    except Exception:
        return None
    if not parts:
        return None
    out = []
    for x in parts:
        if isinstance(x, dict) and x.get('ko'):
            kd = ko(x['ko'], prev='이 사람의 이름은')                   # 유명인 이름은 한국어 발음으로(민우님 2026-10-13)
            kd['end'] = bool(x.get('end')); kd['nohl'] = True          # 문장 끝 쉼 / 뒷면 형광펜 박자에서 제외
            out.append(kd)
        else:
            out.append(x)
    return out


def phrase_split(text, min_words=8):
    """긴 뜻풀이 한 줄을 두 호흡으로 — 'someone who shines like a star and is clear as glass' →
    ['someone who shines like a star,', 'and is clear as glass']. 한 덩어리로 읽히면 억양이 밋밋해진다(2026-10-04).
    쉼표 → ' and ' → ' but ' 순으로, 가운데에 가까운 자리를 고른다. 짧거나 나눌 자리가 없으면 그대로."""
    words = text.split()
    if len(words) < min_words:
        return [text]
    mid = len(words) / 2
    cands = [i + 1 for i, w in enumerate(words[:-2]) if w.endswith(',') and 3 <= i + 1 <= len(words) - 3]
    if not cands:
        cands = [i for i, w in enumerate(words) if w.lower() in ('and', 'but', 'yet') and 3 <= i <= len(words) - 3]
    if not cands:
        return [text]
    c = min(cands, key=lambda i: abs(i - mid))
    a, b = ' '.join(words[:c]), ' '.join(words[c:])
    return [a if a.endswith(',') else a + ',', b]


RESULT_NAME_FIRST = True                                              # 결과 장면 순서(민우님 2026-11-26): 한국 이름 먼저 → 본명·음차 → 성/이름 매칭. False 면 옛 순서(음차 → 이름 → 매칭)


THEME = ''       # 대본 'theme' — 'xmas' 면 결과 페이지·오버레이에 크리스마스 테마(2026-12-07)
HOOK_CAP_TOP = 0  # 대본 'hook_cap_top' — 테마 훅 카드의 위치(px, 1920 기준). 얼굴을 가리면 내린다(2026-12-09)
HOOK_EYEBROW = ''  # 대본 'hook_eyebrow' — 테마 훅 카드 위 작은 줄(예: ✦ HARRY POTTER ✦)
INTRO_TL = ''    # 대본 'intro_tl' — "Written in Korean, that's" 대신(2026-11-29)
REAL_NAME = ''   # 대본 'real_name' — 변환 입력과 다르게 소개할 본명(발리식 이름 Nyoman Ayu Carmenita 등, 2026-11-29)


def short_result(d, full_en, stage='', pron='Her'):
    """결과 장면(긴 판·짧은 판 공통). 2026-11-26 순서(RESULT_NAME_FIRST):
    "Chiquita's Korean name is, 박리나. Her real name is Riracha Phondechaphiphat. Written in Korean, that's 리라차 폰데차피팟.
     The first name 리라차 becomes 리나, and the last name 폰데차피팟 becomes 박."
    예명이 없으면 "Olivia Rodrigo's Korean name is, 오온비. Her name, written in Korean, is 올리비아 로드리고. The first name …"
    옛 순서(2026-10-26): 음차 → "And turned into a Korean name, it becomes 고세나" → 매칭.
    tl=True 조각은 '이름 발음'이 아니다(글자 떠오르기·밑줄·소리 키움 제외)."""
    kn = ko(d['full_hangul'], prev='이 사람의 한국 이름은', fx=KO_NAME_FX)
    who = stage or full_en
    tf = d.get('translit_full') or ''
    if not tf:
        return ([f"{stage}'s real name is {full_en}."] if stage else []) + [{'text': f"{(stage and 'The') or full_en + chr(39) + 's'} Korean name is", 'pause': GAP_ELLIPSIS}, kn]
    tl = dict(ko(tf, prev='이 사람의 이름을 한국어로 쓰면'), tl=True, end=True)
    n_s = len(d['surname'] or '') if d.get('surname') else 0
    first_tr = d.get('translit') or tf.split(' ')[0]
    last_tr = tf[len(first_tr):].strip() if n_s and tf.startswith(first_tr) else ''
    # 이름/성이 각각 무엇이 되는지(민우님 2026-10-26)
    piece = [{'text': 'The first name', 'pause': GAP_IN}, dict(ko(first_tr, prev='이름은'), tl=True, pause=GAP_IN), 'becomes',
             dict(ko(d['given'], prev='이름은'), tl=True, pause=GAP_COMMA if last_tr else None, end=not last_tr)]
    if last_tr:
        piece += [{'text': 'and the last name', 'pause': GAP_IN}, dict(ko(last_tr, prev='성은'), tl=True, pause=GAP_IN), 'becomes',
                  dict(ko(d['surname'], prev='성은', full=d['full_hangul'], idx=0, stretch=KO_WORD_STRETCH), tl=True, end=True)]
    for p in piece:
        if isinstance(p, dict) and p.get('pause') is None:
            p.pop('pause', None)
    kn_end = dict(kn, end=True)                                        # 이름 뒤에 문장이 이어지므로 문장 끝 쉼
    if RESULT_NAME_FIRST:
        head = [{'text': f"{who}'s Korean name is,", 'pause': GAP_ELLIPSIS}, kn_end]
        if stage:
            intro = [f"{pron} real name is {REAL_NAME or full_en}.", {'text': INTRO_TL or "Written in Korean, that's", 'pause': 0.15}, tl]
        else:
            intro = [{'text': f"{pron} name, written in Korean, is", 'pause': 0.15}, tl]
        return head + intro + piece
    tail = [{'text': "And turned into a Korean name, it becomes", 'pause': GAP_ELLIPSIS}, kn_end]
    if stage:
        return [f"{stage}'s real name is {full_en}.", {'text': "Written in Korean, that's", 'pause': 0.15}, tl] + tail + piece
    return [{'text': f"{full_en}'s name, written in Korean, is", 'pause': 0.15}, tl] + tail + piece


def short_names(d, first, last):
    """짧은 판 성/이름 장면: "Selena became 세나, and Gomez became 고." — 이름 먼저, 성 나중(민우님 2026-10-25)."""
    n_s = len(d['surname'] or '') if d.get('surname') else 0
    g = dict(ko(d['given'], prev='이름은'), pause=0.2)
    if not n_s:
        g['end'] = True
        return [f"{first} became", g]
    sn = dict(ko(d['surname'], prev='성은', full=d['full_hangul'], idx=0, stretch=KO_WORD_STRETCH), end=True)
    return [f"{first} became", g, f"and {last.strip()} became", sn]


def short_repeat(lines):
    """짧은 판(2026-10-24): 이름을 공개한 뒤 "One more time?" 하고 한 번 더 읽는다. result 에 한국어 조각이 하나뿐일 때만."""
    res = lines.get('result')
    if isinstance(res, list):
        kos = [p for p in res if isinstance(p, dict) and p.get('lang')]
        if len(kos) == 1:
            again = dict(kos[0]); kos[0]['end'] = True                     # 첫 이름 뒤는 문장 끝(긴 쉼, 자막 줄 바꿈)
            lines['result'] = res + [{'text': 'One more time?', 'mood': 'bright', 'pause': 0.15}, again]
    return lines


# 이름(한글)이 그대로 흔한 한국어 낱말이기도 한 경우 — (낱말의 한자 또는 None(고유어), 영어 뜻).
# 이름의 한자가 낱말의 한자와 같으면 뜻이 겹치므로 말하지 않는다. 순우리말 이름(is_native)은 이미 그 뜻으로 소개하므로 뺀다. (민우님 2026-12-12)
NAME_WORDS = {
    '신비': ('神祕', '"mystery"'), '소망': ('所望', '"hope"'), '희망': ('希望', '"hope"'), '소원': ('所願', '"a wish"'),
    '은혜': ('恩惠', '"grace"'), '지혜': ('智慧', '"wisdom"'), '예지': ('叡智', '"foresight"'), '지성': ('知性', '"intellect"'),
    '미소': ('微笑', '"a smile"'), '수정': ('水晶', '"crystal"'), '진주': ('眞珠', '"pearl"'), '보배': ('寶貝', '"treasure"'),
    '다정': ('多情', '"warm-hearted"'), '영원': ('永遠', '"forever"'), '유리': ('琉璃', '"glass"'), '인정': ('人情', '"kindness"'),
    '정의': ('正義', '"justice"'), '자유': ('自由', '"freedom"'), '평화': ('平和', '"peace"'), '우주': ('宇宙', '"the universe"'),
    '태양': ('太陽', '"the sun"'), '은하': ('銀河', '"the galaxy"'), '미래': ('未來', '"the future"'), '행복': ('幸福', '"happiness"'),
    '진심': ('眞心', '"sincerity"'), '성실': ('誠實', '"diligence"'), '주연': ('主演', '"the lead role"'), '수영': ('水泳', '"swimming"'),
    '지구': ('地球', '"the Earth"'), '도전': ('挑戰', '"a challenge"'), '세상': ('世上', '"the world"'), '천사': ('天使', '"an angel"'),
    '영웅': ('英雄', '"a hero"'), '보석': ('寶石', '"a jewel"'), '하늘': (None, '"the sky"'), '바다': (None, '"the sea"'),
    '구름': (None, '"a cloud"'), '노을': (None, '"the sunset glow"'), '이슬': (None, '"dew"'), '나비': (None, '"a butterfly"'),
    '소리': (None, '"sound"'), '하나': (None, '"one"'), '보람': (None, '"a sense of reward"'), '슬기': (None, '"wisdom"'),
    '나래': (None, '"wings"'), '시원': (None, '"refreshing"'), '마음': (None, '"heart"'), '사랑': (None, '"love"'), '기쁨': (None, '"joy"'),
    '아라': (None, '"the sea"'), '가람': (None, '"a river"'), '초롱': (None, '"a lantern"'),
    '하루': (None, '"a day"'), '상아': ('象牙', '"ivory"'), '구현': ('具現', '"to bring to life"'),
}


def name_word_extra(d, given_ko):
    """이름이 다른 뜻의 흔한 낱말이기도 하면 그 영어 뜻(따옴표 포함)을, 아니면 None."""
    w = NAME_WORDS.get(given_ko or '')
    if not w or (d.get('is_native') and not d.get('hanja_lines')):   # 한자 풀이가 있으면 고유어 표시가 있어도 덧말(하루 荷婁)
        return None
    hj = ''.join((h.get('hanja') or '') for h in (d.get('hanja_lines') or []))
    if w[0] and hj == w[0]:
        return None
    return w[1]


def build_lines(d, first, last, args):
    """장면별 나레이션(2026-10-03 대본). 한국어 글자는 같은 목소리가 한국어 문맥으로 읽는다(ko)."""
    global _ROM_D
    _ROM_D = d
    full_en = f'{first} {last}'.strip()
    given_ko = d['given']
    n_s = len(d['surname'] or '') if d.get('surname') else 0
    ms = (d.get('meaning_short') or '').strip()
    ms_l = (ms[0].lower() + ms[1:]) if ms else ''
    lines = {}
    # 2026-10-08 대본: 훅(1초 무음 뒤 "X의 한국 이름은? 알아보자") → 입력 장면 없이 결과 카드(포스트잇이 이름을 가렸다가
    # "…is… 문범준" 에서 떼어진다) → 성/이름 형광펜 밑줄 → 한 줄 뜻 형광펜 → 뒷면("왜 그 뜻인지 보여줄게") → 마무리
    stage = (getattr(args, 'stage_name', '') or '').strip()         # 예명(Lady Gaga). 있으면 훅·결과는 예명으로, 입력 장면에서 본명을 소개한다(2026-10-13)
    who = stage or full_en
    lines['hook'] = [f"What's {who}'s Korean name?"]               # "Let's find out!" 뺌(민우님 2026-11-08: 첫 2초 이탈 — 바로 카드로)
    # 예명이면 결과 화면에서 본명을 먼저 소개한다(입력 장면은 없앰 — 시간 단축, 민우님 2026-10-14)
    pron = {'f': 'Her', 'm': 'His'}.get(getattr(args, 'sex_key', 'f'), 'The')
    # (옛 결과 문장 "X's Korean name is" 는 short_result 가 음차 없는 이름에서만 쓴다)
    lines['result'] = short_result(d, full_en, stage, pron=pron)                  # 긴 판도 같은 결과 문장(민우님 2026-10-26): 음차(셀레나 고메스) → 한국 이름(고세나)
    if n_s:
        lines['names'] = ["In Korea, the last name comes first. So", ko(d['surname'], prev='성은', full=d['full_hangul'], idx=0, stretch=KO_WORD_STRETCH),
                          'is the last name, and', ko(given_ko, prev='이름은'), 'is the first.']
    else:
        lines['names'] = ["In Korea, the last name comes first.", ko(given_ko, prev='이름은'), 'is the first name.']
    if ms:
        pcs = phrase_split(ms_l.rstrip('.'))
        lines['meaning'] = ["And it has a meaning:", pcs[0]] + pcs[1:]
        lines['meaning'][-1] = lines['meaning'][-1].rstrip('.,') + '.'
        wx = name_word_extra(d, given_ko)                              # 이름이 그대로 다른 뜻의 낱말이기도 하면(신비 → mystery) 덧말 한 줄(민우님 2026-12-12)
        if wx:
            lines['meaning'] += [{'text': 'Fun fact:', 'extra': True}, dict(ko(given_ko, prev='이름은', stretch=KO_WORD_STRETCH), extra=True, nohl=True),
                                 {'text': f'also means {wx} in Korean.', 'extra': True}]
    # 뒷면: 성씨 한 줄(있을 때만) → 글자별 대표 뜻.  합친 뜻은 meaning 장면에서 이미 말했다.
    back = ["Let me show you why it means that."]
    sl = surname_line(d)
    if n_s and sl:
        back += ["The last name", ko(d['surname'], prev='성은', full=d['full_hangul'], idx=0, stretch=1.0)] + (sl if isinstance(sl, list) else [sl])   # 뒷면은 원래 길이
    hl = d['hanja_lines']
    for i, h in enumerate(hl):
        lead = "In the first name," if (i == 0 and n_s and sl) else ("and" if i == len(hl) - 1 and len(hl) > 1 else "")
        if lead:
            back.append(lead)
        back += [ko(h['syl'], prev='이 글자는', full=d['full_hangul'], idx=n_s + i, stretch=1.0),   # 뒷면 낱글자는 원래 길이(민우님 2026-10-14)
                 f"means {primary_gloss(h['gloss'], h.get('hanja'))}" + ("," if i < len(hl) - 1 else ".")]
    if not hl and d.get('is_native'):
        # 순우리말 이름(빛나 등): 한자가 없으니 뜻을 한 줄로 — 설명문의 'native Korean name meaning "to shine"' 에서 뽑는다
        m = re.search(r'native Korean (?:name|word)(?: meaning| for)?\s*"([^"]+)"', d.get('meaning_en') or '')
        nm = m.group(1).strip().rstrip('.,;') if m else None
        back += ["And the first name", dict(ko(given_ko, prev='이름은', stretch=KO_WORD_STRETCH), nohl=True),
                 f"is a pure Korean word that means {nm}." if nm else "is a pure Korean word, not from Chinese characters."]
    back += [{'text': x['text'], 'mtail': True, 'hl': x.get('hl')} for x in meaning_tail(d.get('meaning_en') or '', ms_l if ms else None, d.get('given'), d.get('given_rom'))]   # "It pictures …" 문장 + 마지막 분위기 문장(민우님 2026-10-17). hl: 뒷면 설명문에서 형광펜 그을 원문 문장
    if args.back_tail:
        back.append(args.back_tail)
    lines['back'] = back
    if getattr(args, 'short', False):                                  # 짧은 판: 뒷면 설명은 빼고, 마지막은 '본문 링크 참고' 한마디
        lines.pop('back', None)
        if getattr(args, 'became', False):
            lines['names'] = short_names(d, first, last)               # "Selena became 세나, and Gomez became 고."(옵션)
        else:
            lines.pop('names', None)
        lines['why'] = {'text': args.why_line or (END_LINE if END_STICKER else SHORT_WHY), 'mood': 'bright'}
        return short_repeat(lines) if args.repeat_name else lines
    lines['why'] = {'text': args.why_line or "Curious why this name? Check the link in bio to see how it was chosen, and try your own name too. Thank you!", 'mood': 'bright'}   # mood=bright: 밝고 활기찬 테이크를 고른다. 댓글 유도는 접음(민우님 2026-10-11: 자기 이름을 댓글에 달 사람은 없다)
    return lines


_WEAK = {'the', 'a', 'an', 'is', 'and', 'of', 'that', 'to', 'like', 'as', 'so', 'in', 'at', 'one', 'with', 'for', 'it'}


def split_caption(sw, max_words=7, max_chars=38):
    """한 문장의 단어들 → 자막 줄들. 쉼표·대시로 뜻 덩어리(절)를 먼저 나눈 뒤 한 줄에 들어가는 만큼 묶는다.
    한 절이 혼자 한 줄을 넘으면 글자 수 한도에서 끊되 the/a/is/and 같은 짧은 말로 줄이 끝나지 않게 한다."""
    chars = lambda ws: len(' '.join(w[0] for w in ws))
    punct = lambda w: bool(re.search(r'[,;:\u2014]$', w[0]))
    if len(sw) <= max_words and chars(sw) <= max_chars:
        return [sw]
    roomy = lambda ws: len(ws) <= max_words + 1 and chars(ws) <= max_chars + 8

    def hard(ws):                                              # 쉼표 없는 긴 절: 한도에서 끊기
        out, cur = [], []
        for w in ws:
            if cur and (len(cur) + 1 > max_words or chars(cur + [w]) > max_chars):
                cut = len(cur)
                while cut > 2 and cur[cut - 1][0].lower().strip(',.;:') in _WEAK:
                    cut -= 1
                out.append(cur[:cut]); cur = cur[cut:]
            cur.append(w)
        if cur:
            out.append(cur)
        return out
    clauses, cur = [], []
    for w in sw:
        cur.append(w)
        if punct(w):
            clauses.append(cur); cur = []
    if cur:
        clauses.append(cur)
    lines_, cur = [], []
    for cl in clauses:
        if cur and roomy(cur + cl):
            cur = cur + cl; continue
        if cur:
            lines_.append(cur); cur = []
        if roomy(cl):
            cur = cl
        else:
            hs = hard(cl); lines_ += hs[:-1]; cur = hs[-1]
    if cur:
        lines_.append(cur)
    if len(lines_) > 1 and len(lines_[-1]) == 1 and len(lines_[-2]) > 3:
        lines_[-1].insert(0, lines_[-2].pop())
    return lines_


def caption_lines(cues, skip=('why',), max_words=7):
    """장면별 소리 시각 → 영어 자막 [{t0,t1,text}]. 단어 시각은 조각의 소리 구간을 글자 수로 나눠 어림하고,
    문장이 끝나면 줄을 바꾸며 한 줄은 max_words 단어 안으로 균등하게 쪼갠다. 한국어 조각은 한글 그대로 한 덩어리."""
    out = []
    for k, c in cues.items():
        if k in skip or not c.get('parts'):
            continue
        words = []                                            # (단어, 시작, 끝)
        for p in c['parts']:
            a, b = p['t'] + p['v0'], p['t'] + p['v1']
            toks = [p['text'] + ('.' if p.get('end') else '')] if p['ko'] else [w for w in p['text'].split() if w]   # 문장 끝 한국어(유명인 이름)는 자막도 거기서 끊는다
            if not toks:
                continue
            wts = [max(1, len(w)) + 1 for w in toks]; tot = sum(wts); x = a
            for w, wt in zip(toks, wts):
                y = x + (b - a) * wt / tot
                if w in ('—', '–', '-') and words:             # 대시는 앞 단어에 붙인다
                    words[-1] = (words[-1][0] + ' ' + w, words[-1][1], y)
                else:
                    words.append((w, x, y))
                x = y
            if p.get('pause') and words:
                words[-1] = words[-1] + ('pause',)             # 뜸을 두는 조각의 마지막 낱말 — 자막은 여기서 끊는다
        sents, cur = [], []                                    # 문장 단위로 자른다
        for w in words:
            # 말줄임표 뒤의 뜸(이름 공개 직전)은 자막도 거기서 끊는다 — 한 줄에 이름까지 미리 보이면 김이 샌다
            if cur and (len(cur[-1]) > 3 or re.search(r'(\u2026|\.\.\.)$', cur[-1][0])) and (len(cur[-1]) > 3 or w[1] - cur[-1][2] > 0.3 or re.search(r'[가-힣]', w[0])):
                sents.append(cur); cur = []                   # 뜸이 짧아도(0.2s) 다음이 한국어 이름이면 끊는다(2026-10-15, Cardi B 에서 이름이 미리 보임)
            cur.append(w)
            if re.search(r'[.!?]["\u201d\u2019\']?$', w[0]):
                sents.append(cur); cur = []
        if cur:
            sents.append(cur)
        lines_ = []
        for sw in sents:
            lines_ += split_caption(sw, max_words)
        for i, ln in enumerate(lines_):
            t0 = ln[0][1] - 0.06
            end = ln[-1][2] + 0.28
            nxt = lines_[i + 1][0][1] - 0.06 if i + 1 < len(lines_) else None
            t1 = min(end, nxt - 0.02) if nxt is not None else end
            out.append({'t0': round(t0, 3), 't1': round(max(t1, t0 + 0.4), 3), 'text': ' '.join(w[0] for w in ln), 'scene': k})
    return out


def build_script(name, sex, args):
    import app as A
    first, _, last = name.partition(' ')
    d = A.convert_name(first, last.strip(), sex, allow_llm=False)
    if 'error' in d:
        sys.exit(f'변환 실패: {d["error"]} — 사전 밖 이름은 먼저 --pull 로 받아 오세요')
    media = None
    if args.hook_media:
        ext = os.path.splitext(args.hook_media)[1].lower()
        media = {'kind': 'video' if ext in ('.mp4', '.webm', '.mov') else 'image', 'ext': ext,
                 'caption': args.hook_caption or f"{(args.stage_name or '').strip() or (first + ' ' + last.strip())}'s Korean name?".replace("  ", " "), 'credit': args.hook_credit}
    script = {
        'ep': f'Korean name · {name}',
        'hook': {'eyebrow': 'What is', 'big': f'{name}’s', 'sub': 'Korean name?', 'media': media},
        'rom': d['full_rom'], 'nSurname': len(d['surname'] or '') if d.get('surname') else 0,
        'outro': {'big': args.outro_big or 'Why this name?', 'sub': args.outro_sub or 'See how it was chosen, and try your own name. Link in bio.', 'hand': 'Thank you! \U0001F517'},
        'given': d['given'], 'hanja': d['hanja'], 'full': d['full_hangul'],
    }
    return script, d, first, last.strip()


# ───────────────────────────── 운영 결과 받아오기(사전 밖 이름)
def pull(name, sex_key):
    if not TOKEN:
        sys.exit('KNAME_VIDEO_TOKEN 이 필요합니다')
    first, _, last = name.partition(' ')
    q = urllib.parse.urlencode({'first': first, 'last': last.strip(), 'g': sex_key})
    res = http_json(f'{PROD}/api/export?{q}', timeout=120)
    cache_dir = os.environ.get('CACHE_DIR', BASE)
    for fname, key in (('translit_cache.json', 'translit_cache'), ('meaning_en_cache.json', 'meaning_en_cache')):
        p = os.path.join(cache_dir, fname)
        cur = {}
        if os.path.exists(p):
            try:
                cur = json.load(open(p, encoding='utf-8'))
            except Exception:
                cur = {}
        cur.update(res.get(key) or {})
        json.dump(cur, open(p, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print(f'  {fname}: +{len(res.get(key) or {})}')
    r = res['result']
    print(f'운영 결과: {name} → {r["full_hangul"]} ({r["hanja"]}, {r["full_rom"]}). 로컬 Flask 를 재시작하면 /demo 에서 쓸 수 있습니다.')


# ───────────────────────────── 녹화
async def record(name, sex_key, P, workdir):
    q = {'names': f'{name}:{sex_key}', 'hold': P['hold'], 'sayat': P['sayat'], 'saydur': f'{P["saydur"]:.2f}',
         'back': P['back'], 'reason': P['reason'], 'reason2': P['reason2'], 'rviews': P['rviews'], 'type': P['type'],
         'filled': P['filled'], 'typesec': P['typesec'], 'typepre': P['typepre'], 'backend': 1 if P.get('backend') else 0,
         'say': 0, 'gap': 0.4, 'intro': f'{name}?', 'card': P['hook'], 'outro': '' if (P.get('tease') or P.get('endsticker')) else 'What’s your name?', 'zoom': 3,   # 짧은 판은 앞면 카드로 끝난다(문구 없음)
         'direct': 1 if P.get('direct') else 0, 'veil': ','.join(f'{v:.3f}' for v in (P.get('veil') or [])),
         'tease': P.get('tease', 0), 'teasehold': P.get('teasehold', 0), 'flip': P.get('flip', 0.35), 'tlat': f"{P.get('tlat', 0):.3f}", 'theme': THEME}
    url = f'{BASE_URL}/demo?' + urllib.parse.urlencode(q)
    events, frames = [], []
    fdir = os.path.join(workdir, 'cap'); os.makedirs(fdir, exist_ok=True)
    from playwright.async_api import async_playwright
    async with async_playwright() as p:
        b = await p.chromium.launch()
        ctx = await b.new_context(viewport={'width': 1080, 'height': 1920}, device_scale_factor=1)
        pg = await ctx.new_page()
        pg.on('console', lambda m: events.append(json.loads(m.text[6:])) if m.text.startswith('KDEMO ') else None)
        cdp = await ctx.new_cdp_session(pg)

        async def on_frame(ev):
            path = os.path.join(fdir, f'{len(frames):05d}.jpg')
            frames.append((ev['metadata']['timestamp'], path))
            with open(path, 'wb') as f:
                f.write(base64.b64decode(ev['data']))
            await cdp.send('Page.screencastFrameAck', {'sessionId': ev['sessionId']})
        cdp.on('Page.screencastFrame', lambda ev: asyncio.ensure_future(on_frame(ev)))

        await pg.goto(url, wait_until='networkidle')
        await cdp.send('Page.startScreencast', {'format': 'jpeg', 'quality': 92, 'maxWidth': 1080, 'maxHeight': 1920, 'everyNthFrame': 1})
        await asyncio.sleep(0.5)
        await pg.click('#overlay')
        est = 1.2 + P['hook'] + P['typepre'] / 1000 + max(P['typesec'], len(name) * P['type'] / 1000 + P['filled']) + 2 + P['hold'] + P['back'] + 1.6 + P['reason'] + P['reason2'] + 1.4 + 0.4 + 3 + P['tail'] + 4 * (P.get('tease', 0) + P.get('flip', 0)) + P.get('teasehold', 0)
        try:
            await pg.wait_for_function("window.__kdemoEnd === true || (document.getElementById('card').style.display==='flex' && "
                                       "document.getElementById('card').textContent.indexOf('What')===0)",
                                       timeout=(est + 20) * 1000)
            await asyncio.sleep(P['tail'])
        except Exception:
            await asyncio.sleep(2)
        await cdp.send('Page.stopScreencast')
        await asyncio.sleep(0.3)
        await b.close()
    return frames, events


def lay_out_frames(frames, t_zero, total, workdir):
    seq = os.path.join(workdir, 'seq'); os.makedirs(seq, exist_ok=True)
    n = int(total * FPS) + 1
    j = 0
    for i in range(n):
        t = t_zero + i / FPS
        while j + 1 < len(frames) and frames[j + 1][0] <= t:
            j += 1
        dst = os.path.join(seq, f'{i:05d}.jpg')
        try:
            os.link(frames[j][1], dst)
        except OSError:
            shutil.copyfile(frames[j][1], dst)
    return seq, n


async def render_overlay(script, T, cues, layout, n_frames, workdir, hook_media):
    from playwright.async_api import async_playwright
    out = os.path.join(workdir, 'ov'); os.makedirs(out, exist_ok=True)
    html = open(os.path.join(HERE, 'overlay.html'), encoding='utf-8').read()
    media_bytes = open(hook_media, 'rb').read() if hook_media else None
    async with async_playwright() as p:
        b = await p.chromium.launch()
        pg = await b.new_page(viewport={'width': 1080, 'height': 1920}, device_scale_factor=1)
        await pg.route(f'{BASE_URL}/__overlay/overlay.html', lambda route: route.fulfill(body=html, content_type='text/html; charset=utf-8'))
        if media_bytes is not None:
            ext = script['hook']['media']['ext']
            ctype = {'.jpg': 'image/jpeg', '.jpeg': 'image/jpeg', '.png': 'image/png', '.webp': 'image/webp',
                     '.mp4': 'video/mp4', '.webm': 'video/webm', '.mov': 'video/quicktime'}.get(ext, 'application/octet-stream')
            await pg.route(f'{BASE_URL}/__overlay/media*', lambda route: route.fulfill(body=media_bytes, content_type=ctype))
            script['hook']['media']['url'] = f'{BASE_URL}/__overlay/media{ext}'
        await pg.goto(f'{BASE_URL}/__overlay/overlay.html', wait_until='networkidle')
        script['theme'] = THEME
        if THEME and script['hook'].get('media') and HOOK_EYEBROW:
            script['hook']['media']['eyebrow'] = HOOK_EYEBROW
        if THEME and script['hook'].get('media') and HOOK_CAP_TOP:
            script['hook']['media']['cap_top'] = HOOK_CAP_TOP
        await pg.evaluate('([s, t, c, l]) => window.setup(s, t, c, l)', [script, T, cues, layout])
        await asyncio.sleep(0.3)
        hook_end = T['type'] - 0.2
        out_h = os.path.join(workdir, 'hl'); os.makedirs(out_h, exist_ok=True)
        prev_sig, prev_path, shots = None, None, 0
        prev_sig_h, prev_path_h, shots_h = None, None, 0
        for i in range(n_frames):
            t = i / FPS
            if hook_media and script['hook']['media']['kind'] == 'video' and t < hook_end + 0.5:
                await pg.evaluate('t => window.seekHook(t)', t)
            # ① 일반 오버레이(투명 PNG → overlay)
            sig = await pg.evaluate('t => window.render(t, "main")', t)
            path = os.path.join(out, f'{i:05d}.png')
            if sig == prev_sig and prev_path:
                os.link(prev_path, path)                 # 화면이 그대로면 찍지 않는다(뒷면·이유 화면은 오버레이가 비어 있다)
            else:
                await pg.screenshot(path=path, omit_background=True); shots += 1
            prev_sig, prev_path = sig, path
            # ② 형광펜 레이어(흰 바탕 PNG → multiply): 형광펜이 없는 프레임은 흰 그림 하나를 공유
            sig_h = await pg.evaluate('t => window.render(t, "hl")', t)
            path_h = os.path.join(out_h, f'{i:05d}.png')
            if sig_h == prev_sig_h and prev_path_h:
                os.link(prev_path_h, path_h)
            else:
                await pg.screenshot(path=path_h, omit_background=False); shots_h += 1
            prev_sig_h, prev_path_h = sig_h, path_h
            if i % 300 == 0:
                print(f'  오버레이 프레임 {i}/{n_frames} (찍은 것 {shots} + 형광펜 {shots_h})')
        await pg.evaluate('t => window.render(t, "main")', 0)
        await b.close()
    return out, out_h


# ───────────────────────────── main
def main():
    global EN_VOICE
    ap = argparse.ArgumentParser()
    ap.add_argument('--name', required=True, help='"Taylor Swift" 또는 "Liam:m"')
    ap.add_argument('--script', default='', help='대본 JSON. 없으면 자동 대본을 이 파일로 내보내고 멈춤, 있으면 그 대본으로 만든다')
    ap.add_argument('--out', default='')
    ap.add_argument('--pull', action='store_true', help='운영 서버에서 변환 결과·캐시를 받아 온다(사전 밖 이름). 영상은 안 만든다')
    ap.add_argument('--hook-media', default='', help='훅 장면 사진/영상 파일(9:16 으로 크롭)')
    ap.add_argument('--hook-caption', default='', help='훅 캡션 = 첫 나레이션 (기본: What\'s X\'s Korean name?)')
    ap.add_argument('--stage-name', default='', help='예명(예: "Lady Gaga"). --name 은 본명. 훅·결과는 예명으로 말하고 입력 장면에서 본명을 소개한다')
    ap.add_argument('--hook-credit', default='', help='사진 출처 한 줄 (CC 표기)')
    ap.add_argument('--hook-secs', type=float, default=1.3, help='훅 화면 초(나레이션은 입력 장면으로 이어진다)')
    ap.add_argument('--typesec', type=float, default=1.5, help='타이핑 시작→제출 초')
    ap.add_argument('--reason-secs', type=float, default=3.0, help='Why this name 화면 초')
    ap.add_argument('--tempo', type=float, default=0, help='영어 나레이션 배속(음높이 유지). 0 = 자동(영어 목소리 1.0, danbi 0.85 — Danbi 는 원속도가 분당 ~235단어로 빨라서)')
    ap.add_argument('--tempo-scene', action='append', default=[], help='장면별 배속, 예: --tempo-scene input=1.1 (기본: input 1.1 — 도입 설명은 빠르게, 민우님 2026-10-04)')
    ap.add_argument('--en-voice', default='', help='영어 조각 목소리: jessica(기본)·laura·sarah·matilda·lily 또는 ElevenLabs voice ID. danbi = 한국어와 같은 목소리')
    ap.add_argument('--takes', type=int, default=4, help='영어 조각마다 몇 번 읽혀 가장 자연스러운 억양을 고를지(1 = 고르지 않음). 글자 수가 그만큼 곱절로 든다')
    ap.add_argument('--no-captions', action='store_true', help='영어 자막을 넣지 않는다')
    ap.add_argument('--outro-big', default=''); ap.add_argument('--outro-sub', default='')
    ap.add_argument('--why-line', default='', help='마지막 화면 나레이션'); ap.add_argument('--why-secs', type=float, default=3.0)
    ap.add_argument('--back-tail', default='', help='뒷면 끝에 덧붙일 한마디(기본 없음)')
    ap.add_argument('--short', action='store_true', help='짧은 판(2026-10-24): 훅 → 이름 → 한 줄 뜻 → 맛보기(뒷면·이유 화면을 --tease 초씩 컷) → 앞면에서 마무리 나레이션. 성/이름·뒷면 설명 없음')
    ap.add_argument('--tease', type=float, default=1.0, help='짧은 판 맛보기 컷 하나의 초')
    ap.add_argument('--became', action='store_true', help='짧은 판: 이름 뒤에 "Selena became 세나, and Gomez became 고." 장면을 넣는다(기본 없음)')
    ap.add_argument('--repeat-name', action='store_true', help='짧은 판: 이름 공개 뒤 "One more time?" 하고 한 번 더 읽기(기본 없음 — 민우님 2026-10-24)')
    ap.add_argument('--flip', type=float, default=0.35, help='짧은 판 맛보기 컷 사이 뒤집기 효과 초')
    ap.add_argument('--filled', type=float, default=0.5, help='이름을 다 입력한 화면을 제출 전에 보여주는 초(로딩 느낌)')
    ap.add_argument('--type', type=int, default=70)
    ap.add_argument('--tail', type=float, default=1.2)
    ap.add_argument('--keep', action='store_true')
    args = ap.parse_args()

    name, _, g = args.name.partition(':')
    sex_key = (g or 'f').strip().lower()[:1] or 'f'
    if args.pull:
        return pull(name, sex_key)
    if not args.out:
        sys.exit('--out 이 필요합니다')
    if args.short and not os.path.basename(args.out).startswith('short_'):   # 짧은 판 파일명은 short_ 로 시작(민우님 2026-10-25)
        args.out = os.path.join(os.path.dirname(args.out), 'short_' + os.path.basename(args.out))

    probe_engine()
    script, d, first, last = build_script(name, SEX.get(sex_key, '여'), args)
    print(f'{name} → {script["full"]} ({script["hanja"]}, {script["rom"]})')
    args.sex_key = sex_key
    lines = build_lines(d, first, last, args)
    if args.script:
        if not os.path.exists(args.script):
            # 자동 대본을 파일로 내보내고 멈춘다 — 사람이 고친 뒤 같은 명령으로 다시 돌리면 그 대본으로 만든다
            doc = {'_설명': ['키(input, result …)는 장면과 효과의 자리입니다. 키는 두고 문장만 고치세요.',
                           '목록([…])은 한 문장을 여러 소리로 나눈 것 — {"text","lang":"ko-KR","frame":…} 부분은 한국어로 읽히고(frame 은 말하지 않는 앞말 — "frame — text — 이렇게 읽어요." 문장 전체를 한국어로 읽힌 뒤 가운데만 씁니다), 그 순간에 효과(브레이스·형광펜)가 붙습니다.',
                           '줄을 지우면 그 장면은 나레이션 없이 짧게 지나갑니다. "audio": "파일경로" 를 주면 TTS 대신 그 소리를 씁니다.',
                           '장면 순서: 훅(캡션만) → input(타이핑) → result(앞면, 이름 발음+밑줄) → names(성/이름 브레이스) → meaning(형광펜) → back(뒷면: 성씨·글자별 뜻·합친 뜻) → why(마지막 화면)'],
                   'name': args.name, 'stage_name': args.stage_name, 'hook_media': args.hook_media, 'hook_credit': args.hook_credit, 'en_voice': args.en_voice or EN_VOICE, 'tempo_scene': dict(TEMPO_BY_SCENE),
                   'hook_caption': script['hook']['media']['caption'] if script['hook'].get('media') else f"{args.name.split(':')[0]}'s Korean name?",
                   'lines': lines}
            json.dump(doc, open(args.script, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
            print(f'대본을 썼습니다: {args.script} — 고친 뒤 같은 명령을 다시 실행하면 그 대본으로 영상을 만듭니다.')
            return
        doc = json.load(open(args.script, encoding='utf-8'))
        if doc.get('real_name'):
            globals()['REAL_NAME'] = doc['real_name']
        if doc.get('intro_tl'):
            globals()['INTRO_TL'] = doc['intro_tl']
        if doc.get('theme'):
            globals()['THEME'] = doc['theme']
        if doc.get('hook_eyebrow'):
            globals()['HOOK_EYEBROW'] = doc['hook_eyebrow']
        if doc.get('hook_cap_top'):
            globals()['HOOK_CAP_TOP'] = int(doc['hook_cap_top'])
        if doc.get('stage_name') and not args.stage_name:
            # 대본의 예명을 명령줄 대신 쓴다 — lines 가 없는 대본(2026-10-21)은 코드 문구를 쓰므로 여기서 다시 만들어야 훅·결과에 예명이 들어간다
            args.stage_name = doc['stage_name']
            lines = build_lines(d, first, last, args)
            if script['hook'].get('media') and not doc.get('hook_caption'):
                script['hook']['media']['caption'] = f"{args.stage_name}'s Korean name?"
        if doc.get('lines'):
            # 대본에 있는 장면만 덮어쓰고, 없는 장면은 코드(build_lines)의 현재 문구를 쓴다(2026-10-17) — 장면을 빼려면 null 로.
            keep = {k: v for k, v in doc['lines'].items() if v not in ('', [])}
            keep = {**lines, **keep}
            keep = {k: v for k, v in keep.items() if v is not None}
            for k, v in keep.items():                         # 옛 대본의 "…is…" → 말줄임표 없이 pause 로(2026-10-16: "…" 뒤에 TTS 가 잡소리를 붙인다)
                if isinstance(v, list):
                    for i, p in enumerate(v):
                        if isinstance(p, str) and re.search(r'(…|\.\.\.)\s*$', p):
                            v[i] = {'text': re.sub(r'\s*(…|\.\.\.)\s*$', '', p), 'pause': GAP_ELLIPSIS}
                            print(f'  (대본 [{k}] 말줄임표 제거: {v[i]["text"]!r} + 뜸 {GAP_ELLIPSIS}s)')
            lines = keep
            if not any(isinstance(p, dict) and p.get('tl') for p in (lines.get('result') or []) if isinstance(lines.get('result'), list)):
                lines['result'] = short_result(d, f'{first} {last}'.strip(), (args.stage_name or '').strip(), pron={'f': 'Her', 'm': 'His'}.get(args.sex_key, 'The'))   # 옛 대본의 결과 문장은 새 카드 문장(음차 → 이름)으로(2026-10-26)
            if args.short:                                        # 짧은 판: 긴 판 대본을 그대로 써도 성/이름·뒷면은 빼고, 옛 'link in bio' 마무리는 짧은 판 문구로
                lines.pop('names', None); lines.pop('back', None)
                w = lines.get('why'); wt = (w.get('text') if isinstance(w, dict) else w) or ''
                if not args.why_line and (END_STICKER or not wt or 'link in bio' in wt.lower()):
                    lines['why'] = {'text': END_LINE if END_STICKER else SHORT_WHY, 'mood': 'bright'}
                if args.repeat_name:
                    short_repeat(lines)
                if args.became:
                    if doc['lines'].get('names') in (None, '', []) or 'last name comes first' in json.dumps(doc['lines'].get('names'), ensure_ascii=False):
                        lines['names'] = short_names(d, first, last)  # 긴 판 대본의 성/이름 장면은 짧은 판 문장으로
                else:
                    lines.pop('names', None)
        args.hook_media = doc.get('hook_media') or args.hook_media
        args.en_voice = args.en_voice or doc.get('en_voice') or ''
        if isinstance(doc.get('tempo_scene'), dict):
            TEMPO_BY_SCENE.clear(); TEMPO_BY_SCENE.update({k: float(v) for k, v in doc['tempo_scene'].items()})
        args.hook_credit = doc.get('hook_credit') or args.hook_credit
        if script['hook'].get('media') is None and args.hook_media:
            ext = os.path.splitext(args.hook_media)[1].lower()
            script['hook']['media'] = {'kind': 'video' if ext in ('.mp4', '.webm', '.mov') else 'image', 'ext': ext,
                                       'caption': (lines.get('hook') if isinstance(lines.get('hook'), str) else None) or script['hook']['big'],
                                       'credit': args.hook_credit}
        if doc.get('hook_caption'):
            if script['hook'].get('media'): script['hook']['media']['caption'] = doc['hook_caption']
            else: script['hook']['big'], script['hook']['eyebrow'], script['hook']['sub'] = doc['hook_caption'], '', ''
        print(f'대본 파일 사용: {args.script}')
    for k, v in lines.items():
        print(f'  [{k}] {v}')

    print('소리 준비…' + ('' if TOKEN else ' (KNAME_VIDEO_TOKEN 없음 → 나레이션은 무음으로 대체)'))
    if args.en_voice:
        EN_VOICE = args.en_voice
    if not args.tempo:
        args.tempo = 0.85 if not EN_VOICES.get(EN_VOICE.lower(), EN_VOICE) else 1.0
    tempo_by = dict(TEMPO_BY_SCENE)
    if args.short:
        tempo_by['why'] = 1.0                                     # 짧은 판 마무리는 원속도(훅과 같게) — 전체 길이를 줄인다
    for kv in args.tempo_scene:
        k, _, v = kv.partition('=')
        if v:
            tempo_by[k.strip()] = float(v)
    print(f'  배속: 기본 {args.tempo}' + (', ' + ', '.join(f'{k} {v}' for k, v in tempo_by.items()) if tempo_by else ''))
    N = fetch_narration(lines, tempo=args.tempo, takes=args.takes, tempo_by=tempo_by)
    nd = {k: v['dur'] for k, v in N.items()}
    # 이름 발음 = result 의 한국어 세그먼트
    say_part = next((p for p, sp in zip(N['result']['parts'], lines['result']) if isinstance(sp, dict) and sp.get('lang') and not sp.get('tl')), N['result']['parts'][-1])
    saydur = say_part[1]

    # 장면 길이 = 나레이션 길이
    direct = 'input' not in lines                                     # 입력 장면 없는 대본(2026-10-08): 훅 → 결과 카드로 바로. 예명이면 입력 장면에서 본명 소개(2026-10-13)
    HOOK_SILENT, RESULT_AT, INPUT_AT = 0.0, 0.2, 0.1                  # 훅 무음 없음(민우님 2026-10-24: 첫 프레임부터 글자·소리) / 카드가 뜬 뒤 나레이션 시작
    if 'hook' in N:
        # 훅 사진은 첫 마디("What's X's Korean name?")까지만. "Let's find out!" 은 다음 카드가 뜨는 위로 이어진다(기다림을 절반으로, 2026-10-12).
        first_part = N['hook']['parts'][0][1] if N['hook'].get('parts') else nd.get('hook', 0)
        hook = max(0.3, HOOK_SILENT + first_part - 0.3)              # 질문이 끝나기 직전에 카드로(민우님 2026-11-08: 전환을 더 빨리)
        hook_end = HOOK_SILENT + nd.get('hook', 0)                   # 훅 나레이션이 끝나는 시각
        card_est = hook + 0.55                                        # 다음 카드가 뜨는 시각 어림(인트로 0.3 + 로드 ~0.25)
        after_hook = max(0.1, hook_end - card_est + 0.1)              # 다음 나레이션은 훅 나레이션이 끝난 뒤에
        RESULT_AT = max(RESULT_AT, after_hook); INPUT_AT = after_hook
    else:
        hook = args.hook_secs
    if direct:
        typing, typepre = 0.0, 0.0
        r_at = RESULT_AT
    else:
        typing = 0.25 + 0.5 + 0.07 * len(name.replace(' ', '')) + 0.2   # 타이핑에 드는 대략의 초
        typepre = max(0.3, INPUT_AT + nd['input'] - typing - 0.2)     # "let's type that in" 과 함께 타이핑 끝나게
        r_at = 0.5                                                    # 결과 카드는 0.7s 돌아 들어온다 — 그 뒤에 나레이션
    # 이름 글자가 나타나는 시각(결과 카드 기준): result 나레이션 속 한국어 조각의 소리 구간을 글자 수로 나눈 자리(오버레이의 음절 밑줄과 같은 계산)
    veil, tlat = [], 0
    if True:
        tt, gaps = r_at, N['result'].get('gaps') or []
        for j, ((path, dd, v0, v1), sp) in enumerate(zip(N['result']['parts'], lines['result'])):
            if isinstance(sp, dict) and sp.get('lang') and sp.get('tl'):
                if not tlat:
                    tlat = max(0.05, tt + v0 - 0.20)                  # 음차 줄은 그 말(첫 tl 조각)을 하기 0.2s 전에 떠오른다
            elif isinstance(sp, dict) and sp.get('lang') and not veil:
                n_syl = max(1, len(re.findall(r'[가-힣]', sp['text']))); slot = (v1 - v0) / n_syl
                veil = [max(0.0, tt + v0 + i * slot - 0.20) for i in range(n_syl)]   # 글자는 소리보다 0.2s 먼저 떠오른다(0.42s 전환이라 소리 때 또렷해진다)
            if veil and tlat:
                break                                                 # 이름이 먼저 나와도(2026-11-26 순서) 음차 줄 시각까지 찾는다
            tt += dd + (gaps[j] if j < len(gaps) else 0)
    sayat = r_at + nd['result'] + 1.0                                 # (발음은 result 안에 있다 — 데모의 발음 자리는 비워 둔다)
    t_names = r_at + nd['result'] + 0.35
    t_meaning = t_names + (nd['names'] + 0.3 if 'names' in nd else 0)
    hold = t_meaning + nd.get('meaning', 0) + 0.6
    back = (0.9 + nd['back'] + 0.5) if 'back' in nd else 0
    P = {'hook': hook, 'typepre': int(typepre * 1000), 'typesec': 0, 'sayat': -1, 'saydur': 0.01,
         'hold': hold, 'back': back, 'reason': 0, 'reason2': 0, 'rviews': 1, 'backend': 1 if back else 0,
         'type': args.type, 'filled': args.filled, 'tail': max(args.why_secs, nd['why'] + 0.5),
         'direct': direct, 'veil': veil, 'tlat': tlat}
    t_why = None
    if args.short and END_STICKER:                                    # 짧은 판 새 마무리(2026-11-26): 앞면 그대로, 뜻 다음에 스티커 + 한마디, 맛보기 없음
        t_why = t_meaning + nd.get('meaning', 0) + 0.45
        P['hold'] = t_why + nd['why'] + 1.3
        P['tease'] = 0; P['endsticker'] = 1; P['tail'] = 0.2
        script['tease'] = False; script['endSticker'] = True
    elif args.short:                                                  # 짧은 판(옛): 뒷면·이유 화면을 tease 초씩 컷으로 보이고 앞면으로. 마무리 나레이션은 맛보기 시작과 함께
        P['tease'] = args.tease; P['flip'] = args.flip
        P['teasehold'] = max(0.5, nd['why'] - 4 * (args.tease + args.flip)) + 1.2   # 맛보기(뒤집기 4번 + 컷 3번 + 앞면 복귀) 뒤, 나레이션이 끝나고 앞면에 1.2초 더
        script['flip'] = args.flip
        P['tail'] = 0.2
        script['tease'] = True
    script['sticky'] = False; script['reveal'] = True                 # 포스트잇은 접음(2026-10-11) — 글자가 발음에 맞춰 나타난다
    if direct:
        script['ep'] = ''                                             # 회차 필은 입력 장면용

    workdir = os.path.join(os.path.dirname(os.path.abspath(args.out)) or '.', '_rec'); os.makedirs(workdir, exist_ok=True)
    frames, events = asyncio.run(record(name, sex_key, P, workdir))
    ev = {e['ev']: e['t'] / 1000 for e in events}
    layout = {k: next((e['data'] for e in events if e['ev'] == k), None) for k in ('layout', 'layout_back', 'layout_reason')}
    t_zero = ev['start'] + 0.9
    T = {k: v - t_zero for k, v in ev.items()}
    T['saydur'] = saydur
    if direct:                                                        # 입력 장면이 없다: 결과 카드가 뜨는 순간 훅이 걷힌다
        T['type'] = T['submit'] = T['result']
    T['card'] = T['result'] - 0.05 if direct else T['type'] - typepre   # 입력 카드가 뜬 시각(훅이 걷히는 때)
    total = max(frames[-1][0], ev.get('outro', frames[-1][0]) + P['tail']) - t_zero
    print(f'프레임 {len(frames)}개, 박자(초): ' + ', '.join(f'{k}={v:.2f}' for k, v in T.items() if not k.startswith('layout')) + f'  길이 {total:.1f}s')

    def cue(k, t, **kw):
        parts, tt = [], t
        gaps = N[k].get('gaps') or []
        for j, ((path, dd, v0, v1), sp) in enumerate(zip(N[k]['parts'], (lines[k] if isinstance(lines[k], list) else [lines[k]]))):
            parts.append({'t': tt, 'dur': dd, 'file': path, 'v0': v0, 'v1': v1, 'ko': isinstance(sp, dict) and bool(sp.get('lang')),
                          'nohl': isinstance(sp, dict) and bool(sp.get('nohl')), 'end': isinstance(sp, dict) and bool(sp.get('end')),
                          'pause': isinstance(sp, dict) and sp.get('pause') is not None, 'mtail': isinstance(sp, dict) and bool(sp.get('mtail')), 'hl': (sp.get('hl') if isinstance(sp, dict) else None),
                          'tl': isinstance(sp, dict) and bool(sp.get('tl')),
                          'extra': isinstance(sp, dict) and bool(sp.get('extra')),   # 뜻 뒤에 붙인 덧말(재미있는 사실) — 형광펜 박자에서 뺀다(2026-12-07)
                          'text': (sp.get('text', '') if isinstance(sp, dict) else sp)})
            tt += dd + (gaps[j] if j < len(gaps) else 0)
        c = {'t': t, 'dur': nd[k], 'v0': N[k]['v0'], 'parts': parts,
             'koStarts': [p['t'] + p['v0'] for p in parts if p['ko'] and not p.get('nohl')]}   # 유명인 이름(nohl)은 형광펜 박자에서 뺀다
        c.update(kw); return c
    R = T['result']
    cues = {}
    def put(k, t, **kw):
        if k in N: cues[k] = cue(k, t, **kw)
    put('hook', HOOK_SILENT)                                          # 훅: 사진 위 1초 무음 뒤 한마디
    put('input', T['card'] + INPUT_AT)
    put('result', R + r_at); put('names', R + t_names); put('meaning', R + t_meaning)
    if 'result' in cues:                                              # 이름/성 매칭 밑줄 박자(2026-10-26): 음차 낱말·한국 이름 묶음을 말하는 순간
        tf = d.get('translit_full') or ''; ftr = d.get('translit') or tf.split(' ')[0]
        ltr = tf[len(ftr):].strip() if tf.startswith(ftr) else ''
        nf = len(ftr.split()); nl = len(ltr.split()); n_s = len(d['surname'] or '') if d.get('surname') else 0
        mp = []
        for p_, sp in zip(cues['result']['parts'], lines['result']):
            if not (isinstance(sp, dict) and sp.get('lang') and sp.get('tl')):
                continue
            tx = sp['text']; ent = {'t': p_['t'] + p_['v0'], 'dur': max(0.3, p_['v1'] - p_['v0'])}
            if tx == ftr and tx != tf:
                mp.append(dict(ent, kind='tl', **{'from': 0, 'to': nf - 1}))
            elif ltr and tx == ltr:
                mp.append(dict(ent, kind='tl', **{'from': nf, 'to': nf + nl - 1}))
            elif tx == d['given']:
                mp.append(dict(ent, kind='name', g=1 if n_s else 0, **{'from': n_s, 'to': len(d['full_hangul']) - 1}))
            elif n_s and tx == d['surname']:
                mp.append(dict(ent, kind='name', g=0, **{'from': 0, 'to': n_s - 1}))
        cues['result']['map'] = mp
    if args.short and 'names' in cues and d.get('surname'):           # 짧은 판은 이름을 먼저 말하지만, 오버레이 브레이스는 [성, 이름] 순이다
        ps = [p for p in cues['names']['parts'] if p['ko'] and not p.get('nohl')]
        sn = [p['t'] + p['v0'] for p in ps if p['text'] == d['surname']]; gv = [p['t'] + p['v0'] for p in ps if p['text'] != d['surname']]
        cues['names']['koStarts'] = sn + gv
    if 'result' in cues:                                              # 음절 밑줄: 이름 발음 구간
        kp = next((p for p in cues['result']['parts'] if p['ko'] and not p.get('tl')), None)   # 음차 조각(tl)은 이름 발음이 아니다
        if kp:
            cues['say'] = {'t': kp['t'], 'dur': kp['dur'], 'v0': kp['v0'], 'v1': kp['v1'], 'parts': [], 'koStarts': []}
    if 'meaning' in cues:                                             # 형광펜: 뜻 문장을 말하는 순간
        mp = [p for p in cues['meaning']['parts'] if not p.get('extra')] or cues['meaning']['parts']   # 한국어 이름 뒤의 뜻풀이 조각들 전체 구간(덧말 제외)
        k0 = min(max([i for i, p in enumerate(mp) if p['ko']] or [0]) + 1, len(mp) - 1)   # 한국어 조각이 없으면 도입구('And it has a meaning:') 다음부터
        cues['meaning']['hlAt'] = mp[k0]['t'] + mp[k0]['v0']; cues['meaning']['hlDur'] = (mp[-1]['t'] + mp[-1]['v1']) - cues['meaning']['hlAt']
    if 'back' in T:                                                   # 맛보기가 없는 판(2026-11-26 스티커 마무리)엔 뒷면 표시가 없다
        put('back', T['back'] + 0.9)
    if 'back' in cues:                                                # 뒷면 형광펜: 성씨 문장이 있을 때만 성씨 줄을 칠하고, 문장이 읽히는 시간만큼 천천히 쓸어간다
        bp = cues['back']['parts']
        ko_i = [i for i, p_ in enumerate(bp) if p_['ko'] and not p_.get('nohl')]
        has_sn = len(ko_i) == len(d['hanja_lines']) + 1
        cues['back']['hasSn'] = has_sn
        if has_sn:
            # 성씨 문단 형광펜: 성씨 글자를 말할 때부터 이름 설명("In the first name," / "And the first name") 직전까지
            a_ = bp[ko_i[0]]; end_i = len(bp) - 1
            for j in range(ko_i[0] + 1, len(bp)):
                if re.match(r'(in|and) the first name', bp[j]['text'].strip().lower()):
                    end_i = j - 1; break
            b_ = bp[end_i]
            cues['back']['snDur'] = max(1.0, (b_['t'] + b_['v1']) - (a_['t'] + a_['v0']))
            cues['back']['snRank'] = any('most common' in bp[j]['text'] for j in range(ko_i[0], end_i + 1))   # 순위 문장을 읽으면 카드의 그 문장도 칠한다(2026-10-17)
        cues['back']['tail'] = [{'t': p_['t'] + p_['v0'], 'dur': max(0.5, p_['v1'] - p_['v0']), 'text': p_.get('hl') or p_['text']} for p_ in bp if p_.get('mtail') and (p_.get('hl') or p_['text'])]   # 설명문 문장 형광펜(2026-10-17): 원문 문장(hl)에 긋는다
    if args.short and t_why is not None:
        put('why', R + t_why)                                         # 스티커와 함께(앞면 그대로)
        T['outro'] = total + 100
    elif args.short:
        put('why', T['back'])                                         # 맛보기(뒷면 컷)와 함께 시작
        T['outro'] = total + 100                                      # 전면 아웃트로 카드 없음 — 앞면 카드에서 끝난다
    else:
        put('why', T['outro'] + 0.2)
    script['backKeys'] = []
    script['captions'] = [] if args.no_captions else caption_lines(cues, skip=('hook', 'why') if (args.short and t_why is not None) else (('hook',) if args.short else ('why', 'hook')))   # 훅 캡션 카드가 이미 글을 보여준다; 짧은 판은 마무리 말도 자막으로
    for cp in script['captions']:                                      # 장면별 자막 높이(화면 속 내용을 덜 가리는 자리)
        cp['y'] = CAP_Y.get(cp.pop('scene'), 1290)

    seq, n = lay_out_frames(frames, t_zero, total, workdir)
    ov, hl = asyncio.run(render_overlay(script, T, cues, layout, n, workdir, args.hook_media))

    # ① 소리 먼저 — 큐마다 adelay 로 제자리에 놓고 섞는다. (영상 인코딩과 한 번에 하면 amix 뒤의
    #    오디오 타임스탬프가 깨져 소리가 몇 초 만에 끊기는 일이 있었다 → 두 단계로 나눈다)
    mix_path = os.path.join(workdir, 'mix.m4a')
    cmd = ['ffmpeg', '-y', '-loglevel', 'error']
    fc, k, mix = '', -1, []
    for key, c in cues.items():
        for part in c['parts']:
            k += 1
            cmd += ['-i', part['file']]
            at = int(max(0, part['t']) * 1000)
            vol = f',volume={NAME_GAIN:.3f},alimiter=limit=0.97' if (key == 'result' and part.get('ko') and not part.get('tl') and NAME_GAIN != 1) else ''   # 결과 장면의 한국 이름 조각만(음차 제외)
            fc += f'[{k}:a]aformat=sample_rates=44100:channel_layouts=stereo{vol},adelay={at}|{at}[a{k}];'
            mix.append(f'[a{k}]')
    fc += f'{"".join(mix)}amix=inputs={len(mix)}:normalize=0:dropout_transition=0,apad[a]'
    cmd += ['-filter_complex', fc, '-map', '[a]', '-t', f'{n / FPS:.3f}', '-c:a', 'aac', '-b:a', '160k', '-ar', '44100', mix_path]
    subprocess.run(cmd, check=True)
    # ② 영상(앱 화면 + 오버레이) + 소리
    # 형광펜은 곱하기(multiply)로 — 종이만 노랗게 물들고 글자는 검게 남는다. 그 위에 일반 오버레이를 알파로 얹는다.
    cmd = ['ffmpeg', '-y', '-loglevel', 'error', '-framerate', str(FPS), '-i', os.path.join(seq, '%05d.jpg'),
           '-framerate', str(FPS), '-i', os.path.join(hl, '%05d.png'),
           '-framerate', str(FPS), '-i', os.path.join(ov, '%05d.png'), '-i', mix_path,
           '-filter_complex', f'[0:v]format=gbrp[b];[1:v]format=gbrp[h];[b][h]blend=all_mode={"screen" if THEME == "doom" else "multiply"}:shortest=1,format=rgba[m];'   # 어두운 테마는 형광펜을 빛(screen)으로(2026-12-09)
                              
                              '[m][2:v]overlay=0:0:format=auto:eof_action=endall,format=yuv420p[v]',
           '-map', '[v]', '-map', '3:a', '-c:a', 'copy',
           '-t', f'{n / FPS:.3f}', '-c:v', 'libx264', '-preset', 'medium', '-crf', '18', '-r', str(FPS),
           '-g', str(FPS), '-keyint_min', str(FPS), '-sc_threshold', '0', '-bf', '0', '-profile:v', 'main', '-level', '4.0',
           '-movflags', '+faststart', args.out]
    subprocess.run(cmd, check=True)
    a_dur = float(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries', 'stream=duration', '-of', 'csv=p=0', args.out],
                                 capture_output=True, text=True).stdout.strip() or 0)
    if a_dur < n / FPS - 1:
        print(f'  경고: 오디오 길이 {a_dur:.1f}s < 영상 {n / FPS:.1f}s')
    print(f'완성: {args.out}  ({dur(args.out):.1f}s)')
    json.dump({'lines': lines, 'captions': script.get('captions'), 'cues': {k: {kk: vv for kk, vv in v.items() if kk != 'parts'} for k, v in cues.items()}, 'T': T},
              open(os.path.splitext(args.out)[0] + '.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
    if not args.keep:
        shutil.rmtree(workdir, ignore_errors=True)


if __name__ == '__main__':
    main()
