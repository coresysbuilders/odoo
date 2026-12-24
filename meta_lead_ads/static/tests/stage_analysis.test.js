import { describe, expect, test } from "@odoo/hoot";
import { animationFrame, click, queryAllTexts, select } from "@odoo/hoot-dom";
import { defineMetaLeadAdsModels } from "@meta_lead_ads/../tests/meta_lead_ads_test_helpers";
import {
    defineModels,
    mockService,
    models,
    mountWithCleanup,
    onRpc,
    patchWithCleanup,
} from "@web/../tests/web_test_helpers";
import { downloadFile } from "@web/core/network/download";

import { MetaStageAnalysis } from "@meta_lead_ads/stage_analysis/stage_analysis";

class MetaAccount extends models.Model {
    _name = "meta.account";
}

defineMetaLeadAdsModels();
defineModels([MetaAccount]);

describe.current.tags("desktop");

const COUNTS = {
    total: 10, open: 6, won: 0, lost: 4, archived: 0, lost_leads: 1, lost_opps: 3,
    stages: { 1: 6 }, lost_stages: { 1: 4 }, reasons: { 7: 1, 0: 3 },
    reason_lost_leads: { 7: 1 }, reason_lost_opps: { 0: 3 },
};

function payload(extra = {}) {
    return {
        can_open_leads: true,
        stages: [
            { key: "1", name: "New", is_won: false },
            { key: "4", name: "Won", is_won: true },
        ],
        reasons: [
            { key: "7", name: "Too expensive" },
            { key: "0", name: "No reason given" },
        ],
        campaigns: [{ ...COUNTS, key: "C1", campaign_ids: ["C1"], name: "Spring" }],
        total: { ...COUNTS, campaign_ids: [] },
        ...extra,
    };
}

async function mountReport(data) {
    onRpc("meta.account", "get_stage_analysis", () => data);
    await mountWithCleanup(MetaStageAnalysis, { props: { action: {} } });
    await animationFrame();
}

test("shows stages, lost reasons and the stage when lost", async () => {
    await mountReport(payload());
    expect(queryAllTexts(".o_meta_table_stages thead th")).toEqual([
        "Campaign", "Leads", "New", "Won", "Lost",
    ]);
    expect(queryAllTexts(".o_meta_table_reasons tbody th")).toEqual([
        "Too expensive", "No reason given",
    ]);
    expect(".o_meta_table_lost thead th:last").toHaveText("No reason given");
    await click(".o_meta_drill_btn:last");
    await animationFrame();
    expect(".o_meta_table_lost thead th:last").toHaveText("New");
});

test("a number opens its leads, lost ones included", async () => {
    mockService("action", {
        doAction(action) {
            expect.step(action.res_model);
            expect(action.context.active_test).toBe(false);
            expect(action.domain).toEqual([["id", "=", 1]]);
        },
    });
    onRpc("meta.account", "get_stage_analysis_domain", ({ kwargs }) => {
        expect(kwargs.campaign_ids).toEqual(["C1"]);
        expect(kwargs.bucket).toBe("lost");
        expect(kwargs.period_mode).toBe("all");
        return [["id", "=", 1]];
    });
    await mountReport(payload());
    await click(".o_meta_table_stages tbody tr:first td:last button");
    await animationFrame();
    expect.verifySteps(["crm.lead"]);
});

test("each table opens the leads behind its own numbers", async () => {
    const calls = [];
    mockService("action", { doAction() {} });
    onRpc("meta.account", "get_stage_analysis_domain", ({ kwargs }) => {
        const { campaign_ids, bucket, stage_id, reason_id, lead_type } = kwargs;
        calls.push([campaign_ids, bucket, stage_id, reason_id, lead_type]);
        return [];
    });
    await mountReport(payload());
    const open = async (selector) => {
        await click(selector);
        await animationFrame();
        return calls.pop().map((value) => value ?? null);
    };
    expect(await open(".o_meta_table_stages tbody tr:first td:eq(1) button")).toEqual([
        ["C1"], "open", 1, null, null,
    ]);
    expect(await open(".o_meta_table_reasons tbody tr:first td:first button")).toEqual([
        null, "lost", null, 7, "lead",
    ]);
    expect(await open(".o_meta_table_reasons tbody tr:last td:eq(1) button")).toEqual([
        null, "lost", null, 0, "opportunity",
    ]);
    expect(await open(".o_meta_table_reasons tbody tr:last td:last button")).toEqual([
        null, "lost", null, 0, null,
    ]);
    expect(await open(".o_meta_table_lost tbody tr:first td:last button")).toEqual([
        ["C1"], "lost", null, 0, null,
    ]);
    await click(".o_meta_drill_btn:last");
    await animationFrame();
    expect(await open(".o_meta_table_lost tbody tr:first td:last button")).toEqual([
        ["C1"], "lost", 1, null, null,
    ]);
});

test("numbers are plain text without CRM access", async () => {
    await mountReport(payload({ can_open_leads: false }));
    expect(".o_meta_cell_btn").toHaveCount(0);
    expect(".o_meta_table_stages .o_meta_cell_count").not.toHaveCount(0);
});

test("a custom range waits for both dates", async () => {
    onRpc("meta.account", "get_stage_analysis", () => {
        expect.step("load");
        return payload();
    });
    await mountWithCleanup(MetaStageAnalysis, { props: { action: {} } });
    await animationFrame();
    await click("#o_meta_stage_period");
    await select("custom");
    await animationFrame();
    expect("#o_meta_stage_from").toHaveCount(1);
    expect.verifySteps(["load"]);
});

const SUMMER = {
    ...COUNTS, key: "C2", campaign_ids: ["C2"], name: "Summer",
    total: 3, open: 2, lost: 1, lost_leads: 1, lost_opps: 0,
    stages: { 1: 2 }, lost_stages: { 1: 1 }, reasons: { 7: 1 },
    reason_lost_leads: { 7: 1 }, reason_lost_opps: {},
};

test("the campaign filter narrows every table and the export", async () => {
    const data = payload();
    data.campaigns.push(SUMMER);
    patchWithCleanup(downloadFile, {
        _download: (blob, filename) => expect.step(`${filename} ${blob.size}`),
    });
    onRpc("meta.account", "get_stage_analysis_xlsx", ({ kwargs }) => {
        expect.step(`export ${kwargs.campaign}`);
        return { filename: "report.xlsx", content: btoa("abc") };
    });
    onRpc("meta.account", "get_stage_analysis_domain", ({ kwargs }) => {
        expect.step(`open ${kwargs.campaign_ids}`);
        return [];
    });
    mockService("action", { doAction() {} });
    await mountReport(data);
    expect(queryAllTexts(".o_meta_table_stages tbody th")).toEqual([
        "Spring", "Summer", "All campaigns",
    ]);
    await click(".o_meta_stage_export");
    await animationFrame();
    expect.verifySteps(["export null", "report.xlsx 3"]);

    await click("#o_meta_stage_campaign");
    await select("C2");
    await animationFrame();
    expect(queryAllTexts(".o_meta_table_stages tbody th")).toEqual(["Summer"]);
    expect(queryAllTexts(".o_meta_table_reasons tbody th")).toEqual(["Too expensive"]);
    expect(queryAllTexts(".o_meta_table_lost tbody th")).toEqual(["Summer"]);
    expect(".o_meta_kpi_value:first").toHaveText("3");
    expect(".o_meta_row_total").toHaveCount(0);
    await click(".o_meta_table_reasons tbody tr:first td:last button");
    await click(".o_meta_stage_export");
    await animationFrame();
    expect.verifySteps(["open C2", "export C2", "report.xlsx 3"]);

    await click("#o_meta_stage_campaign");
    await select("");
    await animationFrame();
    expect(".o_meta_table_stages tbody tr").toHaveCount(3);
});

test("a campaign without leads in the period stays selected", async () => {
    let calls = 0;
    onRpc("meta.account", "get_stage_analysis", () =>
        calls++ ? payload() : payload({ campaigns: [SUMMER] })
    );
    await mountWithCleanup(MetaStageAnalysis, { props: { action: {} } });
    await animationFrame();
    await click("#o_meta_stage_campaign");
    await select("C2");
    await animationFrame();
    await click("#o_meta_stage_period");
    await select("month");
    await animationFrame();
    expect(".o_meta_dash_empty").toHaveCount(1);
    expect("#o_meta_stage_campaign").toHaveValue("C2");
    expect("#o_meta_stage_campaign option:last").toHaveText("Summer");
    expect(".o_meta_stage_export").toHaveAttribute("disabled");
});

test("shows an empty state", async () => {
    await mountReport(payload({ campaigns: [], total: { ...COUNTS, total: 0 } }));
    expect(".o_meta_dash_empty").toHaveCount(1);
    expect(".o_meta_stage_table").toHaveCount(0);
});
