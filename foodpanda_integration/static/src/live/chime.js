/** @odoo-module **/

/** How many Live Orders screens are open in this tab (they show new orders themselves). */
export const liveScreen = { open: 0 };

/** Notifications replayed by the bus after a reload are old: only recent ones alert. */
export function isRecent(payload) {
    return !payload.at || Date.now() / 1000 - payload.at < 120;
}

/** A short two-note chime made with Web Audio (no sound file to load). */
export function playChime() {
    try {
        const Ctx = window.AudioContext || window.webkitAudioContext;
        const ctx = new Ctx();
        const notes = [
            [880, 0],
            [1318.5, 0.16],
            [1760, 0.32],
        ];
        for (const [freq, at] of notes) {
            const osc = ctx.createOscillator();
            const gain = ctx.createGain();
            osc.type = "sine";
            osc.frequency.value = freq;
            const t = ctx.currentTime + at;
            gain.gain.setValueAtTime(0.0001, t);
            gain.gain.exponentialRampToValueAtTime(0.25, t + 0.02);
            gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.45);
            osc.connect(gain).connect(ctx.destination);
            osc.start(t);
            osc.stop(t + 0.5);
        }
        setTimeout(() => ctx.close(), 1200);
    } catch {
        // Audio blocked until the user interacts with the page: the pop-up still shows.
    }
}
