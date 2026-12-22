package fr.razhalpox.gt7engineer;

import java.util.ArrayList;
import java.util.List;

/** État de la course : dernière image de télémétrie, tours terminés, conso, arrêts. */
public final class RaceState {
    private static final class Lap {
        int n, ms; Double fuel; boolean pit; double fuelEnd;
    }

    private Gt7.Frame live;
    private Long curMs;
    private final List<Lap> laps = new ArrayList<>();
    private long lastRx;
    public volatile String mode = "attente"; // attente | live | demo
    private Integer lap;
    private double lapFuel;      // NaN : essence au début du tour inconnue (coupure de réception)
    private long lapT0;
    private boolean pit;         // arrêt au stand pendant ce tour
    private Double prevFuel;
    private boolean moved;       // la voiture a roulé depuis le début du tour
    private long stillSince = -1; // arrêtée depuis (arrêt au stand sans essence)
    private double minFuel = Double.NaN; // plus bas niveau de carburant du tour en cours
    // entrée dans la voie des stands, vue ici à 60 images/s (les écrans la reçoivent dans chaque image : pit_lane)
    private final java.util.ArrayDeque<double[]> pitBuf = new java.util.ArrayDeque<>(); // {t, vitesse, gaz, rupteur}
    private boolean pitLane;
    private long stillT = -1;          // dernière fois immobile depuis plus de 3 s
    private long visitT = -1;          // passage aux stands en cours : dernière image dans la voie ou à l'arrêt
    private boolean cont, contFuel;    // le passage a commencé au tour d'avant (box après la ligne) ; essence ajoutée après la ligne
    private boolean zero;              // tour 0 vu (grille, chargement) depuis le début du tour en cours
    private boolean inPause, pauseLive; private long pauseT; private double pauseX, pauseZ; // pauseLive : la course continue menu ouvert
    private long last = -1;            // heure de l'image précédente (pour voir les coupures de réception)
    // entrée aux stands dans GT7 : la voiture passe d'un coup de ~200 km/h à 0 et reste figée quelques secondes
    // (transition vers la voie des stands), alors qu'aucun freinage ne peut faire ça. Signature immédiate.
    private long prevT = -1; private int prevLap = -1; // dernière image à plus de 40 km/h
    // rediffusion (replay) de GT7 : la télémétrie arrive avec « voiture sur la piste » à faux tout du long.
    // Reconnue après 2 s de roulage dans cet état ; on la traite alors comme une course (arrêts compris).
    private boolean gt7Replay; private long offSince = -1;
    private boolean onTrack(Gt7.Frame d) { return d.onTrack || gt7Replay; }
    private long dropT = -1; private double dropX, dropZ;

    private boolean teleport(Gt7.Frame d, long now) {
        boolean ok = onTrack(d) && !d.paused && !d.loading && d.lap >= 1;
        // de >40 km/h à l'arrêt en moins de 0,4 s (en rediffusion, GT7 lisse la chute sur 2-3 images)
        if (ok && prevT >= 0 && d.speed < 3 && now - prevT <= 400 && now >= prevT && d.lap == prevLap && dropT < 0) { dropT = now; dropX = d.x; dropZ = d.z; }
        else if (dropT >= 0 && (!ok || d.speed > 3 || Math.abs(d.x - dropX) > 0.5 || Math.abs(d.z - dropZ) > 0.5 || now - dropT > 15000)) dropT = -1;
        if (d.speed > 40) { prevT = now; prevLap = d.lap; }
        return dropT >= 0 && now - dropT >= 300; // figée depuis 0,3 s : ce n'est pas un choc contre un mur
    }

    /** Limiteur de la voie des stands : vitesse figée (±1,2 km/h) entre 30 et 110 km/h sans freiner,
     *  depuis 1,2 s, gaz à 0 (GT7 conduit seul dans la voie ; avec du gaz, c'est une courbe en piste).
     *  Même règle que planb.js. */
    private boolean pitLaneCheck(Gt7.Frame d, long now) {
        if (!onTrack(d) || d.paused || d.loading || d.speed < 30 || d.speed > 110 || d.brake > 5) { pitBuf.clear(); return false; }
        if (!pitBuf.isEmpty() && now < pitBuf.peekLast()[0]) pitBuf.clear();
        boolean spin = false;
        for (double x : d.slip) if (Math.abs(x) >= 15) spin = true;
        boolean rev = d.revLimit || (d.rpmHi > 1000 && d.rpm >= d.rpmHi * 0.95) || spin;
        pitBuf.addLast(new double[]{now, d.speed, d.throttle, rev ? 1 : 0});
        while (!pitBuf.isEmpty() && now - pitBuf.peekFirst()[0] > 2500) pitBuf.pollFirst();
        return flat(now, 1200, false); // gaz à 0 : GT7 conduit seul dans la voie des stands
    }

    private boolean flat(long now, int w, boolean fast) {
        double first = -1, mn = 1e9, mx = -1e9;
        boolean allLo = true;
        for (double[] x : pitBuf) {
            if (now - x[0] > w) continue;
            if (first < 0) first = x[0];
            if (x[3] > 0) return false;
            mn = Math.min(mn, x[1]); mx = Math.max(mx, x[1]);
            if (x[2] >= 5) allLo = false;
        }
        if (first < 0 || now - first < w - 150 || mx - mn > 1.2) return false;
        return allLo;
    }

    public synchronized void reset(String newMode) {
        live = null; curMs = null; laps.clear(); lastRx = 0; lap = null; prevFuel = null; pit = false;
        moved = false; stillSince = stillT = -1; minFuel = Double.NaN; visitT = -1; cont = contFuel = zero = false; inPause = false; last = -1;
        pitBuf.clear(); pitLane = false; prevT = -1; dropT = -1; gt7Replay = false; offSince = -1;
        mode = newMode;
    }

    private void newLap(Gt7.Frame d, long t0, boolean known) {
        lap = d.lap; lapT0 = t0; minFuel = d.fuel; lapFuel = known ? d.fuel : Double.NaN;
        pit = contFuel = zero = false; stillSince = stillT = -1;
        if (inPause && !pauseLive) pauseT = t0;
    }

    /** Pause (course hors ligne) : la voiture est figée, le chrono du tour s'arrête avec elle.
     *  En ligne, la course continue menu ouvert : la voiture avance, le chrono aussi. */
    private void trackPause(Gt7.Frame d, long now) {
        if (d.paused) {
            if (!inPause) { inPause = true; pauseLive = false; pauseT = now; pauseX = d.x; pauseZ = d.z; }
            else if (!pauseLive && Math.abs(d.x - pauseX) + Math.abs(d.z - pauseZ) > 2) pauseLive = true;
        } else if (inPause) {
            if (!pauseLive && lapT0 > 0) lapT0 += now - pauseT;
            inPause = false;
        }
    }

    public synchronized void update(Gt7.Frame d, long now) {
        lastRx = System.currentTimeMillis(); // horloge réelle (en relecture, « now » est l'heure de la course enregistrée)
        if (d.onTrack) { gt7Replay = false; offSince = -1; }
        else if (!d.paused && !d.loading && d.speed > 20) {
            if (offSince < 0) offSince = now;
            else if (now - offSince >= 2000) gt7Replay = true;
        } else if (!gt7Replay) offSince = -1;
        boolean racing = onTrack(d) && !d.paused && !d.loading;
        trackPause(d, now);
        // passage aux stands : de l'entrée dans la voie jusqu'au retour à plus de 130 km/h
        boolean tp = teleport(d, now);
        pitLane = pitLaneCheck(d, now) || tp;
        if (pitLane || (visitT >= 0 && d.speed < 1 && racing)) visitT = now;
        else if (visitT >= 0 && (d.speed > 130 || now - visitT > 60000)) visitT = -1;
        boolean inPits = visitT >= 0;
        if (!inPits) cont = false;
        // ravitaillement : le carburant remonte (GT7 remplit petit à petit : on compare au plus bas du tour)
        boolean refuel = (prevFuel != null && d.fuel > prevFuel + 0.5) || (!Double.isNaN(minFuel) && d.fuel > minFuel + 0.5);
        minFuel = Double.isNaN(minFuel) ? d.fuel : Math.min(minFuel, d.fuel);
        prevFuel = d.fuel;
        // arrêt au stand sans essence (pneus seuls) : voiture immobile plus de 3 s après avoir roulé
        if (d.speed > 30) moved = true;
        if (moved && d.speed < 1 && racing) {
            if (stillSince < 0) stillSince = now;
            else if (now - stillSince >= 3000) stillT = now;
        } else stillSince = -1;
        // arrêt au stand : essence ajoutée, ou voiture immobile 3 s PENDANT un passage aux stands (un tête-à-queue ou
        // l'attente sur la grille ne comptent pas). Au T1, il faut avoir vu les stands : au départ, GT7 peut remettre le plein.
        if ((refuel && (lap == null || lap > 1 || inPits)) || (inPits && stillT >= 0 && now - stillT < 30000)) {
            if (!cont) pit = true;
            else if (refuel) { contFuel = true; minFuel = d.fuel; } // box après la ligne : suite de l'arrêt déjà compté au tour d'avant
        }
        // retour au T1 après la grille ou un chargement : c'est un nouveau départ (le chrono repart de zéro)
        boolean restart = zero && d.lap == 1 && lap != null && lap == 1;
        if (d.lap <= 0 && lap != null && lap >= 1) {
            zero = true; // tour 0 en pleine course (chargement, menu) : on garde l'historique
        } else if (lap == null || d.lap < lap || restart) { // nouvelle course
            laps.clear();
            newLap(d, now, true);
            moved = false; visitT = -1; cont = false;
        } else if (d.lap > lap) {                           // tour terminé
            // réception coupée pendant le passage de la ligne : l'essence à cet instant est inconnue (la conso des deux tours
            // aussi), mais le temps officiel du tour donne l'heure du passage, donc le chrono en cours
            boolean gap = last >= 0 && now - last > 2000;
            long t0 = now;
            if (gap && d.lap - lap == 1 && last <= lapT0 + d.lastMs && lapT0 + d.lastMs <= now) t0 = lapT0 + d.lastMs;
            if (lap >= 1 && d.lastMs > 0) {
                Lap l = new Lap();
                l.n = d.lap - 1; l.ms = d.lastMs; l.pit = pit;
                l.fuel = pit || contFuel || gap || Double.isNaN(lapFuel) ? null : Math.round(Math.max(0.0, lapFuel - d.fuel) * 1000) / 1000.0;
                l.fuelEnd = Math.round(d.fuel * 100) / 100.0;
                laps.add(l);
                while (laps.size() > 500) laps.remove(0);
            }
            boolean go = pit && inPits;                     // la ligne coupe la voie des stands : l'arrêt continue
            newLap(d, t0, !gap);
            cont = go;
            moved = d.speed > 30;
        } else zero = false;
        last = now;
        curMs = lapT0 > 0 ? (inPause && !pauseLive ? pauseT : now) - lapT0 : null;
        live = d;
    }

    /** Télémétrie reçue il y a moins de 2,5 s. */
    public synchronized boolean isFresh() { return System.currentTimeMillis() - lastRx <= 2500; }

    static void num(StringBuilder b, double v) {
        if (Double.isNaN(v) || Double.isInfinite(v)) b.append("null"); else b.append(v);
    }

    static void arr(StringBuilder b, double[] a) {
        b.append('[');
        for (int i = 0; i < a.length; i++) { if (i > 0) b.append(','); num(b, a[i]); }
        b.append(']');
    }

    /** Champs d'une image de télémétrie, au même format que le relais Python (sans l'accolade de fin). */
    static void frameFields(StringBuilder b, Gt7.Frame d) {
        b.append("{\"x\":"); num(b, d.x);
        b.append(",\"y\":"); num(b, d.y);
        b.append(",\"z\":"); num(b, d.z);
        b.append(",\"slip\":"); arr(b, d.slip);
        b.append(",\"boost\":"); num(b, d.boost);
        b.append(",\"oil_p\":"); num(b, d.oilP);
        b.append(",\"pkt\":").append(d.pkt);
        b.append(",\"rpm\":"); num(b, d.rpm);
        b.append(",\"fuel\":"); num(b, d.fuel);
        b.append(",\"fuel_cap\":"); num(b, d.fuelCap);
        b.append(",\"speed\":"); num(b, d.speed);
        b.append(",\"water\":"); num(b, d.water);
        b.append(",\"oil\":"); num(b, d.oil);
        b.append(",\"tyres\":"); arr(b, d.tyres);
        b.append(",\"lap\":").append(d.lap);
        b.append(",\"total_laps\":").append(d.totalLaps);
        b.append(",\"best_ms\":").append(d.bestMs);
        b.append(",\"last_ms\":").append(d.lastMs);
        b.append(",\"pos\":").append(d.pos);
        b.append(",\"cars\":").append(d.cars);
        b.append(",\"rpm_lo\":").append(d.rpmLo);
        b.append(",\"rpm_hi\":").append(d.rpmHi);
        b.append(",\"gear\":").append(d.gear);
        b.append(",\"gear_sug\":").append(d.gearSug);
        b.append(",\"throttle\":"); num(b, d.throttle);
        b.append(",\"brake\":"); num(b, d.brake);
        b.append(",\"on_track\":").append(d.onTrack);
        b.append(",\"paused\":").append(d.paused);
        b.append(",\"loading\":").append(d.loading);
        b.append(",\"rev_limit\":").append(d.revLimit);
        b.append(",\"asm\":").append(d.asm);
        b.append(",\"tcs\":").append(d.tcs);
        b.append(",\"car\":").append(d.car);
    }

    /** Une image complète en JSON (enregistrement des courses). */
    static String frameJson(Gt7.Frame d, long t) {
        StringBuilder b = new StringBuilder(700);
        frameFields(b, d);
        b.append(",\"t\":").append(t).append('}');
        return b.toString();
    }

    /** Même JSON que le relais Python, envoyé 10 fois par seconde aux écrans. */
    public synchronized String snapshotJson() {
        long now = System.currentTimeMillis();
        boolean stale = now - lastRx > 2500;
        String m = stale && !"demo".equals(mode) && !"replay".equals(mode) ? "attente" : mode;
        StringBuilder b = new StringBuilder(4096);
        b.append("{\"mode\":\"").append(m).append("\",\"live\":");
        Gt7.Frame d = live;
        if (d == null) b.append("{}");
        else {
            frameFields(b, d);
            b.append(",\"cur_ms\":").append(curMs == null ? "null" : curMs.toString());
            b.append(",\"pit_lane\":").append(pitLane);
            b.append(",\"gt7_replay\":").append(gt7Replay);
            b.append('}');
        }
        b.append(",\"laps\":[");
        for (int i = 0; i < laps.size(); i++) {
            Lap l = laps.get(i);
            if (i > 0) b.append(',');
            b.append("{\"n\":").append(l.n).append(",\"ms\":").append(l.ms).append(",\"fuel\":");
            if (l.fuel == null) b.append("null"); else num(b, l.fuel);
            b.append(",\"pit\":").append(l.pit).append(",\"fuel_end\":"); num(b, l.fuelEnd);
            b.append('}');
        }
        b.append("],\"t\":").append(now / 1000.0).append('}');
        return b.toString();
    }
}
