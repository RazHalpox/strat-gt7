# -*- coding: utf-8 -*-
"""
SimRaceDash V3 - programme relais pour PC Windows.

Recoit la telemetrie de Gran Turismo 7 envoyee par la PS5 sur le reseau local,
la dechiffre, et l'envoie en direct au dashboard ouvert sur ton telephone.

Aucune installation a part Python 3 : tout est dans ce fichier.

Lancement :  double-clic sur lancer.bat
Mode demo :  double-clic sur lancer-demo.bat (donnees simulees, sans PS5)
Relecture :  double-clic sur rejouer-course.bat (rejoue la derniere course enregistree)
             ou  python gt7_relais.py --replay [fichier] [--vitesse 5]

Chaque reception de la PS5 est enregistree dans le dossier "enregistrements" (les 10 dernieres).
"""
import glob
import gzip
import json
import math
import os
import random
import socket
import struct
import sys
import threading
import time
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from urllib.parse import parse_qs, urlparse

HTTP_PORT = 8777            # le dashboard s'ouvre sur http://IP-DU-PC:8777
PS5_SEND_PORT = 33739       # port de la PS5 qui recoit le "heartbeat"
LOCAL_RECV_PORT = 33740     # port du PC qui recoit la telemetrie
HERE = os.path.dirname(os.path.abspath(__file__))
WEB_DIR = os.path.join(HERE, "web")
CONFIG = os.path.join(HERE, "config.json")
REC_DIR = os.path.join(HERE, "enregistrements")

# --------------------------------------------------------------------------
# Salsa20 (dechiffrement des paquets GT7), en Python pur
# --------------------------------------------------------------------------
GT7_KEY = b"Simulator Interface Packet GT7 ver 0.0"[:32]
MASK = 0xFFFFFFFF


def _rotl(v, c):
    return ((v << c) & MASK) | (v >> (32 - c))


def _salsa20_block(key_words, nonce_words, counter):
    c = (0x61707865, 0x3320646E, 0x79622D32, 0x6B206574)  # "expand 32-byte k"
    s = [c[0], *key_words[:4], c[1], nonce_words[0], nonce_words[1],
         counter & MASK, (counter >> 32) & MASK, c[2], *key_words[4:], c[3]]
    x = s[:]
    for _ in range(10):
        for a, b, cc, d in ((0, 4, 8, 12), (5, 9, 13, 1), (10, 14, 2, 6), (15, 3, 7, 11),
                            (0, 1, 2, 3), (5, 6, 7, 4), (10, 11, 8, 9), (15, 12, 13, 14)):
            x[b] ^= _rotl((x[a] + x[d]) & MASK, 7)
            x[cc] ^= _rotl((x[b] + x[a]) & MASK, 9)
            x[d] ^= _rotl((x[cc] + x[b]) & MASK, 13)
            x[a] ^= _rotl((x[d] + x[cc]) & MASK, 18)
    return struct.pack("<16I", *[(x[i] + s[i]) & MASK for i in range(16)])


def salsa20_xor(key, nonce, data):
    kw = struct.unpack("<8I", key)
    nw = struct.unpack("<2I", nonce)
    out = bytearray(len(data))
    for blk in range((len(data) + 63) // 64):
        ks = _salsa20_block(kw, nw, blk)
        start = blk * 64
        chunk = data[start:start + 64]
        for i, b in enumerate(chunk):
            out[start + i] = b ^ ks[i]
    return bytes(out)


# Cles des formats "A" (296 octets, celui que l'appli demande), "B" (316) et "~" (344). La PS5 envoie le meme format a tout
# le reseau : si une autre appli de telemetrie en demande un plus long, on le lit aussi (il commence par les memes donnees).
GT7_XOR = (0xDEADBEAF, 0xDEADBEEF, 0x55FABB4F)


def decrypt_gt7(data):
    if len(data) < 0x128:
        return None
    iv1 = struct.unpack_from("<I", data, 0x40)[0]
    for x in GT7_XOR:
        nonce = struct.pack("<II", iv1 ^ x, iv1)
        if salsa20_xor(GT7_KEY, nonce, data[:4]) == b"0S7G":      # "G7S0"
            return salsa20_xor(GT7_KEY, nonce, data[:0x128])
    return None


def parse_gt7(p):
    f = lambda off: struct.unpack_from("<f", p, off)[0]
    i32 = lambda off: struct.unpack_from("<i", p, off)[0]
    i16 = lambda off: struct.unpack_from("<h", p, off)[0]
    flags = struct.unpack_from("<H", p, 0x8E)[0]
    gear = p[0x90]
    v = f(0x4C)                                   # vitesse de la voiture, m/s
    radius = [f(0xB4), f(0xB8), f(0xBC), f(0xC0)]  # rayon des pneus, m
    wheel = [abs(f(0xA4)), abs(f(0xA8)), abs(f(0xAC)), abs(f(0xB0))]  # rotation des roues, rad/s
    return {
        "x": f(0x04), "y": f(0x08), "z": f(0x0C),
        "slip": wheel_slip(wheel, radius, v),
        "boost": f(0x50) - 1.0,
        "oil_p": f(0x54),
        "pkt": i32(0x70),
        "rpm": f(0x3C),
        "fuel": f(0x44),
        "fuel_cap": f(0x48),
        "speed": f(0x4C) * 3.6,
        "water": f(0x58),
        "oil": f(0x5C),
        "tyres": [f(0x60), f(0x64), f(0x68), f(0x6C)],
        "lap": i16(0x74),
        "total_laps": i16(0x76),
        "best_ms": i32(0x78),
        "last_ms": i32(0x7C),
        "pos": i16(0x84),
        "cars": i16(0x86),
        "rpm_lo": i16(0x88),
        "rpm_hi": i16(0x8A),
        "gear": gear & 0x0F,
        "gear_sug": gear >> 4,
        "throttle": p[0x91] / 2.55,
        "brake": p[0x92] / 2.55,
        "on_track": bool(flags & 1),
        "paused": bool(flags & 2),
        "loading": bool(flags & 4),
        "rev_limit": bool(flags & 32),
        "asm": bool(flags & 1024),
        "tcs": bool(flags & 2048),
        "car": i32(0x124),
    }


def wheel_slip(wheel, radius, v):
    """Glissement de chaque roue en % : negatif = blocage (roue plus lente que la voiture),
    positif = patinage (roue plus rapide). 0 a l'arret ou a tres basse vitesse."""
    out = []
    for w, r in zip(wheel, radius):
        if v < 3 or not (0.1 < r < 1.0):
            out.append(0.0)
        else:
            out.append(round(max(-100.0, min(100.0, (w * r - v) / v * 100)), 1))
    return out


# --------------------------------------------------------------------------
# Etat de la course : tours, conso, arrets
# --------------------------------------------------------------------------
class RaceState:
    def __init__(self):
        self.lock = threading.Lock()
        self.live = {}
        self.laps = []           # historique des tours termines
        self.last_rx = 0.0
        self.mode = "attente"    # attente | live | demo
        self._lap = None
        self._lap_fuel = None
        self._lap_t0 = None
        self._pit = False        # arret au stand pendant ce tour
        self._prev_fuel = None
        self._moved = False      # la voiture a roule depuis le debut du tour
        self._still_since = None # arretee depuis (arret au stand sans essence)
        self._still_t = None     # derniere fois immobile depuis plus de 3 s
        self._min_fuel = None    # plus bas niveau de carburant du tour en cours
        self._visit = None       # passage aux stands en cours : derniere image dans la voie ou a l'arret
        self._cont = False       # le passage aux stands a commence au tour d'avant (box place apres la ligne)
        self._cont_fuel = False  # ... et l'essence a ete ajoutee apres la ligne
        self._zero = False       # tour 0 vu (grille, chargement) depuis le debut du tour en cours
        self._pause = None       # (t, x, z) au debut de la pause ; t = 0 si la course continue menu ouvert
        self._last = None        # heure de l'image precedente (pour voir les coupures de reception)
        self._pit_buf = []       # entree dans la voie des stands : (t, vitesse, gaz, rupteur)
        self._prev = None        # (t, vitesse, tour) de l'image precedente
        self._drop = None        # (t, x, z) : voiture figee d'un coup (transition vers la voie des stands)
        self.gt7_replay = False  # rediffusion GT7 : la voiture roule mais GT7 dit "pas sur la piste"
        self._off_since = None

    def _teleport(self, d, now):
        """Entree aux stands dans GT7 : la voiture passe d'un coup de ~200 km/h a 0 et reste figee quelques secondes
        (transition vers la voie des stands), ce qu'aucun freinage ne peut faire. Signature immediate."""
        v = d.get("speed") or 0
        ok = d.get("on_track") and not d.get("paused") and not d.get("loading") and (d.get("lap") or 0) >= 1
        p = self._prev   # derniere image a plus de 40 km/h : (t, vitesse, tour)
        # de >40 km/h a l'arret en moins de 0,4 s (en rediffusion, GT7 lisse la chute sur 2-3 images)
        if ok and p and v < 3 and now - p[0] <= 0.4 and now >= p[0] and d.get("lap") == p[2] and not self._drop:
            self._drop = (now, d.get("x"), d.get("z"))
        elif self._drop and (not ok or v > 3 or abs((d.get("x") or 0) - (self._drop[1] or 0)) > 0.5
                             or abs((d.get("z") or 0) - (self._drop[2] or 0)) > 0.5 or now - self._drop[0] > 15):
            self._drop = None
        if v > 40:
            self._prev = (now, v, d.get("lap"))
        return bool(self._drop) and now - self._drop[0] >= 0.3   # figee depuis 0,3 s : pas un choc contre un mur

    def _pit_lane(self, d, now):
        """Limiteur de la voie des stands, vu ici a chaque image (60/s) : vitesse figee (+-1,2 km/h) entre 30 et
        110 km/h sans gaz ni frein depuis 1,2 s (GT7 conduit seul dans la voie). Meme regle que planb.js."""
        v = d.get("speed") or 0
        if not d.get("on_track") or d.get("paused") or d.get("loading") or v < 30 or v > 110 or (d.get("brake") or 0) > 5:
            self._pit_buf = []
            return False
        t = now * 1000
        if self._pit_buf and t < self._pit_buf[-1][0]:
            self._pit_buf = []
        hi, rpm = d.get("rpm_hi") or 0, d.get("rpm") or 0
        rev = bool(d.get("rev_limit")) or (hi > 1000 and rpm >= hi * 0.95) or any(abs(x) >= 15 for x in (d.get("slip") or []))
        self._pit_buf.append((t, v, d.get("throttle") or 0, rev))
        self._pit_buf = [x for x in self._pit_buf if t - x[0] <= 2500]

        def flat(w, fast):
            b = [x for x in self._pit_buf if t - x[0] <= w]
            if not b or t - b[0][0] < w - 150 or any(x[3] for x in b):
                return False
            vs = [x[1] for x in b]
            if max(vs) - min(vs) > 1.2:
                return False
            return all(x[2] < 5 for x in b)       # gaz a 0 : GT7 conduit seul dans la voie des stands
        return flat(1200, False)

    def _new_lap(self, lap, fuel, now, known=True):
        self._lap, self._lap_t0, self._min_fuel = lap, now, fuel
        self._lap_fuel = fuel if known else None      # None : essence au debut du tour inconnue (coupure)
        self._pit = self._cont_fuel = self._zero = False
        self._still_since = self._still_t = None
        if self._pause and self._pause[0]:
            self._pause = (now, self._pause[1], self._pause[2])

    def _track_pause(self, d, now):
        """Pause (course hors ligne) : la voiture est figee, le chrono du tour s'arrete avec elle.
        En ligne, la course continue menu ouvert : la voiture avance, le chrono aussi."""
        if d["paused"]:
            x, z = d.get("x") or 0, d.get("z") or 0
            if self._pause is None:
                self._pause = (now, x, z)
            elif self._pause[0] and abs(x - self._pause[1]) + abs(z - self._pause[2]) > 2:
                self._pause = (0, 0, 0)
        elif self._pause is not None:
            if self._pause[0] and self._lap_t0:
                self._lap_t0 += now - self._pause[0]
            self._pause = None

    def update(self, d, now=None):
        now = now or time.time()
        with self.lock:
            self.last_rx = time.time()   # horloge reelle (en relecture, "now" est l'heure de la course enregistree)
            # rediffusion (replay) de GT7 : la telemetrie arrive avec "voiture sur la piste" a faux tout du long.
            # Reconnue apres 2 s de roulage dans cet etat ; on la traite alors comme une course (arrets compris).
            if d.get("on_track"):
                self.gt7_replay, self._off_since = False, None
            elif not d.get("paused") and not d.get("loading") and (d.get("speed") or 0) > 20:
                if self._off_since is None:
                    self._off_since = now
                elif now - self._off_since >= 2:
                    self.gt7_replay = True
            elif not self.gt7_replay:
                self._off_since = None
            if self.gt7_replay:
                d = dict(d, on_track=True)
            lap = d["lap"]
            fuel = d["fuel"]
            spd = d["speed"]
            racing = d["on_track"] and not d["paused"] and not d["loading"]
            self._track_pause(d, now)
            # passage aux stands : de l'entree dans la voie jusqu'au retour a plus de 130 km/h
            pl = self._teleport(d, now)
            pl = self._pit_lane(d, now) or pl
            if pl or (self._visit is not None and spd < 1 and racing):
                self._visit = now
            elif self._visit is not None and (spd > 130 or now - self._visit > 60):
                self._visit = None
            in_pits = self._visit is not None
            if not in_pits:
                self._cont = False
            # ravitaillement : le carburant remonte (GT7 remplit petit a petit : on compare au plus bas du tour)
            refuel = (self._prev_fuel is not None and fuel > self._prev_fuel + 0.5) or \
                     (self._min_fuel is not None and fuel > self._min_fuel + 0.5)
            self._min_fuel = fuel if self._min_fuel is None else min(self._min_fuel, fuel)
            self._prev_fuel = fuel
            # arret au stand sans essence (pneus seuls) : voiture immobile plus de 3 s apres avoir roule
            if spd > 30:
                self._moved = True
            if self._moved and spd < 1 and racing:
                if self._still_since is None:
                    self._still_since = now
                elif now - self._still_since >= 3:
                    self._still_t = now
            else:
                self._still_since = None
            # arret au stand : essence ajoutee, ou immobile 3 s PENDANT un passage aux stands (un tete-a-queue ou
            # l'attente sur la grille ne comptent pas). Au T1, il faut avoir vu les stands (plein remis au depart).
            if (refuel and (self._lap is None or self._lap > 1 or in_pits)) or \
                    (in_pits and self._still_t is not None and now - self._still_t < 30):
                if not self._cont:
                    self._pit = True
                elif refuel:             # box apres la ligne : c'est la suite de l'arret deja compte au tour d'avant
                    self._cont_fuel = True
                    self._min_fuel = fuel
            # retour au T1 apres la grille ou un chargement : c'est un nouveau depart (le chrono repart de zero)
            restart = self._zero and lap == 1 and self._lap == 1
            if lap <= 0 and self._lap is not None and self._lap >= 1:
                self._zero = True                          # tour 0 en pleine course (chargement, menu) : on garde l'historique
            elif self._lap is None or lap < self._lap or restart:   # nouvelle course
                self.laps = []
                self._new_lap(lap, fuel, now)
                self._moved, self._visit, self._cont = False, None, False
            elif lap > self._lap:                          # tour termine
                # reception coupee pendant le passage de la ligne : l'essence a cet instant est inconnue (la conso des
                # deux tours aussi), mais le temps officiel du tour donne l'heure du passage, donc le chrono en cours
                gap, t0 = self._last is not None and now - self._last > 2, now
                if gap and lap - self._lap == 1 and self._last <= self._lap_t0 + d["last_ms"] / 1000 <= now:
                    t0 = self._lap_t0 + d["last_ms"] / 1000
                if self._lap >= 1 and d["last_ms"] > 0:
                    unknown = self._pit or self._cont_fuel or gap or self._lap_fuel is None
                    used = None if unknown else max(0.0, self._lap_fuel - fuel)
                    self.laps.append({"n": lap - 1, "ms": d["last_ms"],
                                      "fuel": round(used, 3) if used is not None else None,
                                      "pit": self._pit, "fuel_end": round(fuel, 2)})
                    self.laps = self.laps[-500:]
                self._cont = self._pit and in_pits         # la ligne coupe la voie des stands : l'arret continue
                self._new_lap(lap, fuel, t0, not gap)
                self._moved = spd > 30
            else:
                self._zero = False
            self._last = now
            t_cur = self._pause[0] if self._pause and self._pause[0] else now
            cur = int((t_cur - self._lap_t0) * 1000) if self._lap_t0 else None
            self.live = dict(d, cur_ms=cur, pit_lane=pl, gt7_replay=self.gt7_replay)

    def snapshot(self):
        with self.lock:
            stale = time.time() - self.last_rx > 2.5
            return {"mode": "attente" if stale and self.mode not in ("demo", "replay") else self.mode,
                    "live": self.live, "laps": self.laps, "t": time.time()}


STATE = RaceState()


# --------------------------------------------------------------------------
# Enregistrement des courses (10 images par seconde, ~1 Mo par heure) et relecture
# --------------------------------------------------------------------------
class Recorder:
    KEEP = 10

    def __init__(self):
        self.f = None
        self.t0 = None
        self.last_t = -1000
        self.last_flush = 0.0

    def write(self, d, now):
        try:
            if self.f is None:
                os.makedirs(REC_DIR, exist_ok=True)
                old = sorted(glob.glob(os.path.join(REC_DIR, "course-*.jsonl.gz")), key=os.path.getmtime, reverse=True)
                for o in old[self.KEEP - 1:]:
                    try:
                        os.remove(o)
                    except OSError:
                        pass
                name = time.strftime("course-%Y%m%d-%H%M%S.jsonl.gz")
                self.f = gzip.open(os.path.join(REC_DIR, name), "wt", encoding="utf-8")
                self.t0 = now
                print("  > Enregistrement :", os.path.join("enregistrements", name))
            t = int((now - self.t0) * 1000)
            if t - self.last_t < 95:
                return
            self.last_t = t
            self.f.write(json.dumps(dict(d, t=t), separators=(",", ":")) + "\n")
            if now - self.last_flush > 5:          # un arret brutal ne perd que 5 s
                self.f.flush()
                self.last_flush = now
        except OSError:
            self.f = None

    def close(self):
        try:
            if self.f is not None:
                self.f.close()
        except OSError:
            pass
        self.f = None


REC = Recorder()


def latest_recording():
    files = sorted(glob.glob(os.path.join(REC_DIR, "course-*.jsonl.gz")), key=os.path.getmtime, reverse=True)
    for f in files:
        if os.path.getsize(f) > 200:
            return f
    return None


def replay_loop(path, speed):
    """Rejoue une course enregistree comme si elle arrivait de la PS5."""
    STATE.mode = "replay"
    start = time.time()
    prev = None
    n = 0
    try:
        with gzip.open(path, "rt", encoding="utf-8") as f:
            while True:
                try:
                    line = f.readline()
                except (EOFError, OSError):   # fichier coupe (relais ferme brutalement) : on s'arrete la
                    break
                if not line:
                    break
                try:
                    d = json.loads(line)
                except ValueError:
                    continue
                t = d.pop("t", (prev or 0) + 100)
                d.pop("cur_ms", None)
                d.pop("pit_lane", None)
                d.pop("st", None)
                d.pop("laps", None)        # enregistrements faits sur iPad : les tours sont recalcules ici
                if prev is not None and t > prev:
                    time.sleep(min(3.0, (t - prev) / 1000.0 / max(0.1, speed)))
                prev = t
                STATE.mode = "replay"
                STATE.update(d, start + t / 1000.0)
                n += 1
    except OSError as e:
        print("  ! Relecture impossible :", e)
        return
    print(f"  > Relecture terminee ({n} images). Les ecrans gardent la fin de la course.")


# --------------------------------------------------------------------------
# Reception PS5
# --------------------------------------------------------------------------
def ps5_loop(ps5_ip, stop=None):
    """stop : threading.Event pour arreter la reception (appli PC : bouton Arreter)."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    sock.bind(("0.0.0.0", LOCAL_RECV_PORT))
    sock.settimeout(1.0)
    last_hb = last_pkt = 0.0
    warned = False
    while not (stop and stop.is_set()):
        now = time.time()
        # la PS5 arrete d'envoyer sans signal regulier ; tant qu'on ne recoit rien, on l'appelle plus souvent
        if now - last_hb > (5 if now - last_pkt < 10 else 2):
            try:
                sock.sendto(b"A", (ps5_ip, PS5_SEND_PORT))
            except OSError as e:
                if not warned:
                    print("  ! Impossible de joindre la PS5 :", e)
                    warned = True
            last_hb = now
        try:
            data, _ = sock.recvfrom(4096)
        except socket.timeout:
            continue
        except OSError:
            time.sleep(0.5)
            continue
        dec = decrypt_gt7(data)
        if not dec:
            continue
        if STATE.mode != "live":
            STATE.mode = "live"
            print("  > Telemetrie GT7 recue. C'est parti !")
        d = parse_gt7(dec)
        now = last_pkt = time.time()
        STATE.update(d, now)
        REC.write(d, now)
    sock.close()


def demo_loop(stop=None):
    """Course simulee : tours de 25 s, conso 2,8 L/tour, arret toutes les 9 tours."""
    STATE.mode = "demo"
    fuel, lap, t_lap, best, pkt, last_ms = 100.0, 1, time.time(), 0, 0, 0
    lap_len = 25.0
    while not (stop and stop.is_set()):
        now = time.time()
        ph = (now - t_lap) / lap_len
        if ph >= 1:
            ms = int(lap_len * 1000 * random.uniform(4.15, 4.25))   # ~1:45 affiche
            best = ms if not best else min(best, ms)
            lap += 1
            t_lap = now
            if lap % 9 == 0:
                fuel = 100.0
            ph = 0
            last_ms = ms
        fuel = max(0.0, fuel - 2.8 * (0.05 / lap_len))
        x = math.sin(ph * 2 * math.pi * 6)
        speed = 150 + 90 * x
        ang = ph * 2 * math.pi
        posx, posz = 600 * math.cos(ang), 250 * math.sin(ang * 2) * 0.6 + 300 * math.sin(ang)
        lock = -random.uniform(18, 35) if (x < -0.85 and random.random() < 0.35) else -random.uniform(0, 4) if x < -0.6 else 0.0
        spin = random.uniform(16, 30) if (0.1 < x < 0.4 and random.random() < 0.25) else random.uniform(0, 5) if x > 0 else 0.0
        rpm = 5200 + 2300 * x
        pkt += 1
        STATE.update({
            "pkt": pkt, "rpm": rpm, "fuel": fuel, "fuel_cap": 100.0, "speed": speed,
            "water": 88.0, "oil": 102.0,
            "tyres": [78 + 9 * x, 80 + 8 * x, 74 + 6 * x, 75 + 7 * x],
            "lap": lap, "total_laps": 0, "best_ms": best, "last_ms": last_ms,
            "pos": 3, "cars": 16, "rpm_lo": 6800, "rpm_hi": 7600,
            "gear": max(1, min(6, int(speed // 45) + 1)), "gear_sug": 15,
            "throttle": max(0, min(100, 60 + 45 * x)), "brake": max(0, min(100, -80 * x)) if x < -0.6 else 0,
            "on_track": True, "paused": False, "loading": False,
            "rev_limit": rpm > 7400, "asm": False, "tcs": x > 0.9, "car": 0,
            "x": posx, "y": 6 * math.sin(ang * 3), "z": posz,
            "slip": [round(lock, 1), round(lock * 0.8, 1), round(spin * 0.4, 1), round(spin, 1)],
            "boost": max(-0.6, 1.4 * x), "oil_p": 4.5 + x,
        }, now)
        time.sleep(0.05)


# --------------------------------------------------------------------------
# Serveur web : dashboard + flux en direct (Server-Sent Events)
# --------------------------------------------------------------------------
class SharedStore:
    """Stratégie partagée entre les écrans (téléphone, iPad, PC) : la dernière version de chaque clé gagne."""
    KEYS = ("gt7-endu-v1", "gt7-plan", "gt7-saved", "gt7-pitack", "gt7-races", "gt7-races-del")

    def __init__(self):
        self.lock = threading.Lock()
        self.items = {}
        self.seq = 0

    def get(self, since):
        with self.lock:
            return {"seq": self.seq, "items": {k: {"v": e["v"], "t": e["t"]} for k, e in self.items.items() if e["s"] > since}}

    def put(self, k, v, t):
        if k not in self.KEYS or not isinstance(v, str) or not isinstance(t, (int, float)):
            return False
        with self.lock:
            cur = self.items.get(k)
            if cur and cur["t"] > t:
                return False
            if cur and cur["v"] == v and cur["t"] == t:
                return True
            self.seq += 1
            self.items[k] = {"v": v, "t": t, "s": self.seq}
            return True


SHARED = SharedStore()


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *a, **kw):
        super().__init__(*a, directory=WEB_DIR, **kw)

    def log_message(self, *a):
        pass

    def end_headers(self):
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def do_GET(self):
        if self.path.startswith("/events"):
            self.send_response(200)
            try:
                self.connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)  # chaque image part tout de suite
            except OSError:
                pass
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Connection", "keep-alive")
            self.end_headers()
            try:
                while True:
                    msg = json.dumps(STATE.snapshot(), separators=(",", ":"))
                    self.wfile.write(("data: " + msg + "\n\n").encode("utf-8"))
                    self.wfile.flush()
                    time.sleep(0.1)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                return
        if urlparse(self.path).path == "/sync":
            q = parse_qs(urlparse(self.path).query)
            try:
                since = int(q.get("since", ["0"])[0])
            except ValueError:
                since = 0
            return self._json(SHARED.get(since))
        if self.path in ("/", ""):
            self.path = "/index.html"
        return super().do_GET()


    def do_POST(self):
        if urlparse(self.path).path != "/sync":
            self.send_error(404)
            return
        try:
            n = int(self.headers.get("Content-Length", "0"))
            if n <= 0 or n > 4_000_000:
                raise ValueError
            d = json.loads(self.rfile.read(n).decode("utf-8"))
            ok = SHARED.put(d.get("k"), d.get("v"), d.get("t"))
        except (ValueError, AttributeError):
            ok = False
        self._json({"ok": ok, "seq": SHARED.seq})

    def _json(self, obj):
        body = json.dumps(obj, separators=(",", ":")).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        # un telephone qui ferme ou recharge la page coupe la connexion : ce n'est pas une erreur
        err = sys.exc_info()[1]
        if isinstance(err, (ConnectionAbortedError, ConnectionResetError, BrokenPipeError, TimeoutError)):
            return
        super().handle_error(request, client_address)


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("10.255.255.255", 1))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def ask_ps5_ip():
    cfg = {}
    if os.path.exists(CONFIG):
        try:
            cfg = json.load(open(CONFIG, encoding="utf-8"))
        except (OSError, ValueError):
            cfg = {}
    ip = cfg.get("ps5_ip", "")
    if ip:
        rep = input(f"  Adresse IP de la PS5 [{ip}] (Entree pour garder) : ").strip()
        ip = rep or ip
    else:
        print("  Sur la PS5 : Parametres > Reseau > Etat de la connexion > Adresse IP")
        ip = input("  Adresse IP de la PS5 (ex. 192.168.1.20) : ").strip()
    cfg["ps5_ip"] = ip
    try:
        json.dump(cfg, open(CONFIG, "w", encoding="utf-8"))
    except OSError:
        pass
    return ip


def main():
    demo = "--demo" in sys.argv
    replay = None
    speed = 1.0
    if "--replay" in sys.argv:
        i = sys.argv.index("--replay")
        nxt = sys.argv[i + 1] if i + 1 < len(sys.argv) else ""
        replay = nxt if nxt and not nxt.startswith("--") else latest_recording()
        if "--vitesse" in sys.argv:
            try:
                speed = float(sys.argv[sys.argv.index("--vitesse") + 1].replace(",", "."))
            except (IndexError, ValueError):
                speed = 1.0
        if not replay or not os.path.isfile(replay):
            print("  Aucun enregistrement a rejouer (dossier 'enregistrements' vide).")
            return
    print()
    print("  ==============================================")
    print("   SIMRACEDASH V3 - relais telemetrie PC")
    print("  ==============================================")
    if replay:
        print(f"  RELECTURE x{speed:g} : {os.path.basename(replay)}")
        threading.Thread(target=replay_loop, args=(replay, speed), daemon=True).start()
    elif demo:
        print("  Mode DEMO : donnees simulees, pas besoin de la PS5.")
        threading.Thread(target=demo_loop, daemon=True).start()
    else:
        ip = ask_ps5_ip()
        if not ip:
            print("  Pas d'adresse IP : arret.")
            return
        threading.Thread(target=ps5_loop, args=(ip,), daemon=True).start()
    srv = Server(("0.0.0.0", HTTP_PORT), Handler)
    url = f"http://{lan_ip()}:{HTTP_PORT}"
    print()
    print("  Sur ton telephone (meme Wi-Fi que le PC), ouvre :")
    print()
    print("      " + url + "/pilote.html   (ecran pilote, iPad en paysage)")
    print("      " + url + "               (dashboard complet)")
    print()
    print("  Laisse cette fenetre ouverte pendant la course. Ctrl+C pour quitter.")
    if not demo and not replay:
        print("  En attente de la telemetrie... (lance une course ou un essai dans GT7)")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n  Arret.")
    finally:
        REC.close()


if __name__ == "__main__":
    main()
