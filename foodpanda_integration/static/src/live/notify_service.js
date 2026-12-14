/** @odoo-module **/

import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { user } from "@web/core/user";
import { isRecent, liveScreen, playChime } from "./chime";

/** New Foodpanda orders: chime + pop-up anywhere in Odoo, for Foodpanda users. */
export const foodpandaNotifyService = {
    dependencies: ["bus_service", "notification", "action", "company"],
    async start(env, { bus_service, notification, action, company }) {
        if (!(await user.hasGroup("foodpanda_integration.group_foodpanda_user"))) {
            return;
        }
        bus_service.subscribe("foodpanda_order/changed", (payload) => {
            if (payload.kind !== "new" || !isRecent(payload) ||
                (payload.company_id && !(payload.company_id in company.allowedCompanies))) {
                return;
            }
            if (localStorage.getItem("foodpanda_live_sound") !== "off") {
                playChime();
            }
            if (liveScreen.open) {
                return;
            }
            const close = notification.add(_t("Order %s is waiting to be accepted.", payload.code), {
                title: _t("New Foodpanda order"),
                type: "warning",
                sticky: false,
                autocloseDelay: 5000,
                buttons: [
                    {
                        name: _t("Open Live Orders"),
                        primary: true,
                        onClick: () => {
                            close();
                            action.doAction("foodpanda_integration.action_foodpanda_live");
                        },
                    },
                ],
            });
        });
        bus_service.start();
    },
};

registry.category("services").add("foodpanda_notify", foodpandaNotifyService);
