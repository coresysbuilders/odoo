/**
 * Meta Lead Ads Integration for Odoo — © 2026 CoreSys Builders. All rights reserved.
 * Licensed under the Odoo Proprietary License v1.0 (OPL-1). Unauthorized copying,
 * redistribution, or resale, in whole or in part, via any medium, is prohibited.
 */
//
// Stage analysis client action: leads per campaign and CRM stage, plus lost
// leads by reason. Counts come from the backend; a click on one opens its
// leads in the CRM list with the user's own access rights.
//
import { Component, onWillStart, proxy, t, useProps } from "@odoo/owl";
import { registry } from "@web/core/registry";
import { _t } from "@web/core/l10n/translation";
import { downloadFile } from "@web/core/network/download";
import { useService } from "@web/core/utils/hooks";
import { useSetupAction } from "@web/search/action_hook";
import { standardActionServiceProps } from "@web/webclient/actions/action_plugin";

// Strongest cell tint. Dark text stays readable on it.
const MAX_TINT = 0.4;

export class MetaCountCell extends Component {
    static template = "meta_lead_ads.MetaCountCell";
    props = useProps({
        count: t.number(),
        base: t.number().optional(), // shows count / base as a percentage
        label: t.string(),
        clickable: t.boolean(),
        onOpen: t.function(),
    });

    get percent() {
        const { count, base } = this.props;
        if (!base || !count) {
            return "";
        }
        const value = (count / base) * 100;
        return value < 1 ? "<1%" : `${Math.round(value)}%`;
    }
}

export class MetaStageAnalysis extends Component {
    static template = "meta_lead_ads.MetaStageAnalysis";
    static components = { MetaCountCell };
    props = useProps(standardActionServiceProps);

    setup() {
        this.orm = useService("orm");
        this.action = useService("action");
        // Coming back from a lead list restores the period and the view.
        const saved = (this.props.state && this.props.state.stageAnalysis) || {};
        this.state = proxy({
            periodMode: saved.periodMode || "all",
            dateFrom: saved.dateFrom || null,
            dateTo: saved.dateTo || null,
            lostBy: saved.lostBy || "reason", // reason | stage
            campaign: saved.campaign || "", // campaign key, "" for all
            exporting: false,
            data: null,
            loading: true,
            error: false,
        });
        useSetupAction({
            // The loaded period, not a custom range still being filled in.
            getLocalState: () => ({
                stageAnalysis: {
                    ...this._loadedSelection,
                    lostBy: this.state.lostBy,
                    campaign: this.state.campaign,
                    campaignName: this._campaignName,
                },
            }),
        });
        // Name of the chosen campaign, for periods in which it has no leads.
        this._campaignName = saved.campaignName || "";
        // A slow older response must not overwrite a newer selection.
        this._reqSeq = 0;
        onWillStart(() => this.load());
    }

    async load() {
        const seq = ++this._reqSeq;
        this.state.loading = true;
        this.state.error = false;
        // Kept so a click filters on the period the figures were loaded for.
        const period = this._periodArgs();
        const { periodMode, dateFrom, dateTo } = this.state;
        try {
            const data = await this.orm.call("meta.account", "get_stage_analysis", period);
            if (seq === this._reqSeq) {
                this.state.data = data;
                this._loadedPeriod = period;
                this._loadedSelection = { periodMode, dateFrom, dateTo };
            }
        } catch {
            if (seq === this._reqSeq) {
                this.state.error = true;
            }
        } finally {
            if (seq === this._reqSeq) {
                this.state.loading = false;
            }
        }
    }

    _periodArgs() {
        const { dateFrom, dateTo, periodMode } = this.state;
        if (periodMode !== "custom") {
            return [null, null, periodMode];
        }
        // "To" is inclusive for the user; the backend range excludes its end.
        const end = new Date(`${dateTo}T00:00:00Z`);
        end.setUTCDate(end.getUTCDate() + 1);
        return [dateFrom, end.toISOString().slice(0, 10), periodMode];
    }

    // ------------------------------------------------------------------ //
    // Controls
    // ------------------------------------------------------------------ //
    get isCustom() {
        return this.state.periodMode === "custom";
    }

    get isRangeReady() {
        const { dateFrom, dateTo } = this.state;
        return !this.isCustom || Boolean(dateFrom && dateTo && dateFrom <= dateTo);
    }

    get isRangeInverted() {
        const { dateFrom, dateTo } = this.state;
        return this.isCustom && Boolean(dateFrom && dateTo && dateFrom > dateTo);
    }

    onPeriodChange(ev) {
        this.state.periodMode = ev.target.value;
        this.refresh();
    }

    onDateChange(field, ev) {
        this.state[field] = ev.target.value || null;
        this.refresh();
    }

    refresh() {
        // A custom range loads once both dates are set.
        if (this.isRangeReady) {
            this.load();
        }
    }

    // ------------------------------------------------------------------ //
    // Campaign filter
    // ------------------------------------------------------------------ //
    get campaignOptions() {
        const campaigns = this.state.data ? this.state.data.campaigns : [];
        const options = campaigns.map(({ key, name }) => ({ key, name }));
        const { campaign } = this.state;
        if (campaign && !options.some((o) => o.key === campaign)) {
            // Keep the choice visible when the period has none of its leads.
            options.push({ key: campaign, name: this._campaignName });
        }
        return options;
    }

    get campaigns() {
        const { campaign, data } = this.state;
        return campaign ? data.campaigns.filter((c) => c.key === campaign) : data.campaigns;
    }

    onCampaignChange(ev) {
        const key = ev.target.value;
        const option = this.campaignOptions.find((o) => o.key === key);
        this._campaignName = option ? option.name : "";
        this.state.campaign = key;
    }

    async exportXlsx() {
        const [date_from, date_to, period_mode] = this._loadedPeriod;
        this.state.exporting = true;
        try {
            const file = await this.orm.call("meta.account", "get_stage_analysis_xlsx", [], {
                date_from,
                date_to,
                period_mode,
                campaign: this.state.campaign || null,
            });
            const type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet";
            const bytes = Uint8Array.from(atob(file.content), (c) => c.charCodeAt(0));
            downloadFile(new Blob([bytes], { type }), file.filename, type);
        } finally {
            this.state.exporting = false;
        }
    }

    // ------------------------------------------------------------------ //
    // Table helpers
    // ------------------------------------------------------------------ //

    // Figures of the whole selection: the chosen campaign, or all of them.
    // Null when the chosen campaign has no leads in the period.
    get totalRow() {
        if (this.state.campaign) {
            return this.campaigns[0] || null;
        }
        return { ...this.state.data.total, campaign_ids: null, name: _t("All campaigns") };
    }

    get hasLeads() {
        const total = this.totalRow;
        return Boolean(total && total.total);
    }

    _withTotal(rows) {
        // A single campaign is its own total.
        return this.state.campaign ? rows : [...rows, this.totalRow];
    }

    get stageRows() {
        return this._withTotal(this.campaigns);
    }

    get stageColumns() {
        const counts = this.totalRow.stages;
        return this.state.data.stages.filter((s) => s.is_won || counts[s.key]);
    }

    get lostRows() {
        return this._withTotal(this.campaigns.filter((c) => c.lost));
    }

    get reasonColumns() {
        const counts = this.totalRow.reasons;
        return this.state.data.reasons.filter((r) => counts[r.key]);
    }

    get lostColumns() {
        const counts = this.totalRow.lost_stages;
        return this.state.lostBy === "reason"
            ? this.reasonColumns
            : this.state.data.stages.filter((s) => counts[s.key]);
    }

    lostCount(row, column) {
        const counts = this.state.lostBy === "reason" ? row.reasons : row.lost_stages;
        return counts[column.key] || 0;
    }

    tint(count, base) {
        const share = base ? (count || 0) / base : 0;
        return share ? `background-color: rgba(0, 82, 254, ${(share * MAX_TINT).toFixed(3)})` : "";
    }

    percent(count, base) {
        return base ? `${Math.round((count / base) * 100)}%` : "—";
    }

    openStage(row, stage) {
        return this.openLeads(row, stage.name, {
            bucket: stage.is_won ? "won" : "open",
            stage_id: Number(stage.key),
        });
    }

    openReason(reason, leadType) {
        return this.openLeads(this.totalRow, reason.name, {
            bucket: "lost",
            reason_id: Number(reason.key),
            lead_type: leadType,
        });
    }

    openLostCell(row, column) {
        const field = this.state.lostBy === "reason" ? "reason_id" : "stage_id";
        return this.openLeads(row, column.name, {
            bucket: "lost",
            [field]: Number(column.key),
        });
    }

    async openLeads(row, title, filter) {
        const [date_from, date_to, period_mode] = this._loadedPeriod;
        const domain = await this.orm.call("meta.account", "get_stage_analysis_domain", [], {
            date_from,
            date_to,
            period_mode,
            campaign_ids: row.campaign_ids,
            ...filter,
        });
        return this.action.doAction({
            type: "ir.actions.act_window",
            name: `${row.name} – ${title}`,
            res_model: "crm.lead",
            views: [
                [false, "list"],
                [false, "form"],
            ],
            domain,
            // Lost leads are archived.
            context: { active_test: false, create: false },
        });
    }
}

registry.category("actions").add("meta_lead_ads.stage_analysis", MetaStageAnalysis);
