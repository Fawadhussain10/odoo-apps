/** @odoo-module **/

import { Component, onMounted, onWillStart, onWillUnmount, proxy, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { useService } from "@web/core/utils/hooks";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";
import { deserializeDateTime } from "@web/core/l10n/dates";
import { _t } from "@web/core/l10n/translation";
import { isRecent, liveScreen, playChime } from "./chime";

const { DateTime } = luxon;

const PREP_CHOICES = [10, 15, 20, 30, 45, 60];

export class FoodpandaLiveOrders extends Component {
    static template = "foodpanda_integration.LiveOrders";
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        this.notification = useService("notification");
        this.busService = useService("bus_service");
        this.prepChoices = PREP_CHOICES;
        this.state = proxy({
            loaded: false,
            board: null,
            now: DateTime.now(),
            busy: {},
            fresh: {},
            prep: {},
            rejecting: null,
            rejectReason: "TOO_BUSY",
            rejectMessage: "",
            dispatching: null,
            showClosed: false,
            tab: "board",
            sound: localStorage.getItem("foodpanda_live_sound") !== "off",
        });
        this.onBus = (payload) => this.onOrderChanged(payload);
        onWillStart(() => this.load());
        onMounted(() => {
            liveScreen.open++;
            this.busService.subscribe("foodpanda_order/changed", this.onBus);
            this.busService.start();
            this.tick = setInterval(() => (this.state.now = DateTime.now()), 1000);
            this.poll = setInterval(() => this.load(), 30000);
        });
        onWillUnmount(() => {
            liveScreen.open--;
            this.busService.unsubscribe("foodpanda_order/changed", this.onBus);
            clearInterval(this.tick);
            clearInterval(this.poll);
        });
    }

    async load() {
        const board = await this.orm.call("foodpanda.order", "get_live_board", []);
        this.state.board = board;
        this.state.loaded = true;
    }

    async onOrderChanged(payload) {
        if (payload.kind === "new" && isRecent(payload)) {
            this.state.fresh[payload.id] = true;
            setTimeout(() => delete this.state.fresh[payload.id], 6000);
        }
        await this.load();
    }

    // --- data ------------------------------------------------------------------------------
    get orders() {
        return this.state.board ? this.state.board.orders : [];
    }
    get newOrders() {
        return this.orders.filter((o) => o.state === "new");
    }
    get preparing() {
        return this.orders.filter((o) => o.state === "accepted");
    }
    get dispatched() {
        return this.orders.filter((o) => o.state === "dispatched");
    }
    get closed() {
        return this.orders.filter((o) => ["rejected", "cancelled", "expired"].includes(o.state));
    }
    get rejectedOrders() {
        return this.state.board ? this.state.board.rejected_orders : [];
    }
    whenDay(value) {
        const d = this.dt(value);
        return d ? d.toFormat("d LLL, h:mm a") : "";
    }
    get isSandbox() {
        return this.state.board && this.state.board.mode === "sandbox";
    }

    // --- formatting --------------------------------------------------------------------------
    money(value) {
        const cur = this.state.board.currency;
        const n = (value || 0).toLocaleString(undefined, {
            minimumFractionDigits: cur.digits,
            maximumFractionDigits: cur.digits,
        });
        return cur.position === "before" ? `${cur.symbol} ${n}` : `${n} ${cur.symbol}`;
    }
    qty(q) {
        return Number.isInteger(q) ? q : q.toFixed(2);
    }
    /** Server datetimes are UTC; shown in the user's local time. */
    dt(value) {
        return value ? deserializeDateTime(value) : null;
    }
    clock(value) {
        const d = this.dt(value);
        return d ? d.toFormat("h:mm a") : "";
    }
    ago(value) {
        const d = this.dt(value);
        if (!d) {
            return "";
        }
        const mins = Math.max(0, Math.floor(this.state.now.diff(d, "minutes").minutes));
        if (mins < 1) {
            return _t("just now");
        }
        if (mins < 60) {
            return _t("%s min ago", mins);
        }
        return _t("%sh %sm ago", Math.floor(mins / 60), mins % 60);
    }
    get nowClock() {
        return this.state.now.toFormat("h:mm:ss a");
    }
    get today() {
        return this.state.now.toFormat("cccc, d LLLL");
    }
    /** Seconds left to accept, and the share of the window left (for the ring). */
    countdown(order) {
        const exp = this.dt(order.expires_at);
        const placed = this.dt(order.placed_at);
        if (!exp) {
            return null;
        }
        const left = Math.floor(exp.diff(this.state.now, "seconds").seconds);
        const total = placed ? Math.max(60, exp.diff(placed, "seconds").seconds) : 600;
        const s = Math.max(0, left);
        return {
            label: left <= 0 ? _t("Expiring") : `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`,
            pct: Math.max(0, Math.min(100, (s / total) * 100)),
            urgent: left < 120,
        };
    }
    /** Preparation progress of an accepted order. */
    progress(order) {
        const acc = this.dt(order.accepted_at);
        if (!acc || !order.prep_minutes) {
            return null;
        }
        const ready = acc.plus({ minutes: order.prep_minutes });
        const done = this.state.now.diff(acc, "seconds").seconds;
        const pct = Math.max(0, Math.min(100, (done / (order.prep_minutes * 60)) * 100));
        const left = Math.ceil(ready.diff(this.state.now, "minutes").minutes);
        return {
            pct,
            readyAt: ready.toFormat("h:mm a"),
            label: left > 0 ? _t("%s min left", left) : _t("Ready"),
            late: left <= 0,
        };
    }
    stateLabel(state) {
        return {
            rejected: _t("Rejected"),
            cancelled: _t("Cancelled"),
            expired: _t("Expired"),
        }[state];
    }
    initials(name) {
        return (name || "?")
            .split(" ")
            .filter(Boolean)
            .slice(0, 2)
            .map((p) => p[0].toUpperCase())
            .join("");
    }
    prepFor(order) {
        return this.state.prep[order.id] || this.state.board.prep_minutes;
    }
    hasMissing(order) {
        return order.items.some((i) => i.missing);
    }

    // --- actions -----------------------------------------------------------------------------
    async run(order, fn) {
        if (this.state.busy[order.id]) {
            return;
        }
        this.state.busy[order.id] = true;
        try {
            await fn();
        } finally {
            delete this.state.busy[order.id];
            await this.load();
        }
    }
    accept(order) {
        if (this.hasMissing(order)) {
            this.notification.add(_t("Choose the products of the unknown items first."), {
                type: "warning",
            });
            return this.openOrder(order);
        }
        return this.run(order, async () => {
            await this.orm.call("foodpanda.order", "action_accept", [[order.id]], {
                prep_minutes: this.prepFor(order),
            });
            this.notification.add(_t("Order %s accepted", order.code), { type: "success" });
            if (order.state === "rejected") {
                this.state.tab = "board";
            }
        });
    }
    openReject(order) {
        this.state.rejecting = order;
        this.state.rejectReason = "TOO_BUSY";
        this.state.rejectMessage = "";
    }
    async confirmReject() {
        const order = this.state.rejecting;
        this.state.rejecting = null;
        await this.run(order, async () => {
            await this.orm.call("foodpanda.order", "action_reject", [
                [order.id],
                this.state.rejectReason,
                this.state.rejectMessage || false,
            ]);
            this.notification.add(_t("Order %s rejected", order.code), { type: "info" });
        });
    }
    openDispatch(order) {
        this.state.dispatching = order;
    }
    async confirmDispatch() {
        const order = this.state.dispatching;
        this.state.dispatching = null;
        await this.run(order, async () => {
            await this.orm.call("foodpanda.order", "action_dispatch", [[order.id]]);
            this.notification.add(_t("Order %s is on its way", order.code), { type: "success" });
        });
    }
    async simulateCancel(order) {
        await this.run(order, () =>
            this.orm.call("foodpanda.order", "action_simulate_cancel", [[order.id]])
        );
    }
    async testOrder() {
        await this.orm.call("foodpanda.order", "simulate_test_order", []);
        await this.load();
    }
    toggleSound() {
        this.state.sound = !this.state.sound;
        localStorage.setItem("foodpanda_live_sound", this.state.sound ? "on" : "off");
        if (this.state.sound) {
            playChime();
        }
    }
    openOrder(order) {
        this.openRecord("foodpanda.order", order.id);
    }
    openRecord(model, id) {
        this.action.doAction({
            type: "ir.actions.act_window",
            res_model: model,
            res_id: id,
            views: [[false, "form"]],
        });
    }
}

registry.category("actions").add("foodpanda_live_orders", FoodpandaLiveOrders);
