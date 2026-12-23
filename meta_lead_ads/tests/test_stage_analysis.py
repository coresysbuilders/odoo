# Meta Lead Ads Integration for Odoo — © 2026 CoreSys Builders. All rights reserved.
# Licensed under the Odoo Proprietary License v1.0 (OPL-1).
# Unauthorized copying, redistribution, or resale of this software, in whole or in
# part, via any medium, is strictly prohibited and constitutes a license violation.
# OPL-1: https://www.odoo.com/documentation/18.0/legal/licenses.html#odoo-apps

"""Tests for the stage analysis report (meta.account.get_stage_analysis)."""
import base64
import io
import json

from openpyxl import load_workbook

from odoo.exceptions import AccessError, UserError
from odoo.tests.common import TransactionCase, new_test_user, tagged

from .test_dashboard_metrics import DashboardFixtureMixin
from .test_multi_company import MultiCompanyFixtureMixin


@tagged('post_install', '-at_install')
class TestStageAnalysis(MultiCompanyFixtureMixin, DashboardFixtureMixin,
                        TransactionCase):

    def setUp(self):
        super().setUp()
        self.reason = self.env['crm.lost.reason'].create({'name': 'SA Price'})
        self.analyst = new_test_user(
            self.env, 'sa_analyst',
            groups='base.group_user,meta_lead_ads.group_meta_admin,'
                   'sales_team.group_sale_manager')
        # Alpha: 2 open, 1 won, 1 lost lead with a reason, 1 lost opportunity
        # without one. Beta: only a lost lead. One open lead has no campaign.
        day = self.win_from
        self.open_leads = (self._mk_lead(day, campaign='Alpha')
                           | self._mk_lead(day, campaign='Alpha',
                                           lead_type='opportunity'))
        self.won = self._mk_lead(day, campaign='Alpha', won=True,
                                 lead_type='opportunity')
        self.lost_lead = self._mk_lead(day, campaign='Alpha')
        self.lost_lead.action_set_lost(lost_reason_id=self.reason.id)
        self.lost_opp = self._mk_lead(day, campaign='Alpha',
                                      lead_type='opportunity')
        self.lost_opp.action_archive()
        self.beta = self._mk_lead(self.prior_from, campaign='Beta')
        self.beta.action_set_lost(lost_reason_id=self.reason.id)
        self.blank = self._mk_lead(day)

    def _report(self, **kw):
        return self.Account.with_user(self.analyst).get_stage_analysis(**kw)

    def _rows(self, **kw):
        return {r['name']: r for r in self._report(**kw)['campaigns']}

    def test_campaign_buckets(self):
        row = self._rows()['Alpha']
        self.assertEqual(
            [row[k] for k in ('total', 'open', 'won', 'lost', 'archived')],
            [5, 2, 1, 2, 0])
        self.assertEqual(row['stages'], {
            str(self.open_stage.id): 2, str(self.won_stage.id): 1})
        self.assertEqual(row['lost_stages'], {str(self.open_stage.id): 2})

    def test_lost_reasons_split_by_type(self):
        row = self._rows()['Alpha']
        key = str(self.reason.id)
        self.assertEqual((row['lost_leads'], row['lost_opps']), (1, 1))
        self.assertEqual(row['reasons'], {key: 1, '0': 1})
        self.assertEqual(row['reason_lost_leads'], {key: 1})
        self.assertEqual(row['reason_lost_opps'], {'0': 1})
        self.assertEqual(self._report()['reasons'][-1]['key'], '0')

    def test_campaign_with_only_lost_leads_keeps_its_name(self):
        row = self._rows()['Beta']
        self.assertEqual((row['total'], row['lost']), (1, 1))

    def test_lost_in_a_won_stage_is_lost(self):
        self.won.action_archive()
        row = self._rows()['Alpha']
        self.assertEqual((row['won'], row['lost']), (0, 3))

    def test_archived_with_probability_is_kept_apart(self):
        self.env.cr.execute(
            "UPDATE crm_lead SET active = false, probability = 20 "
            "WHERE id = %s", (self.open_leads[0].id,))
        self.env.invalidate_all()
        row = self._rows()['Alpha']
        self.assertEqual((row['total'], row['open'], row['archived']),
                         (5, 1, 1))

    def test_totals_add_up(self):
        data = self._report()
        for row in data['campaigns'] + [data['total']]:
            self.assertEqual(row['total'], row['open'] + row['won']
                             + row['lost'] + row['archived'])
            self.assertEqual(sum(row['stages'].values()),
                             row['open'] + row['won'])
            for field in ('reasons', 'lost_stages'):
                self.assertEqual(sum(row[field].values()), row['lost'])
        for key in ('total', 'open', 'won', 'lost'):
            self.assertEqual(sum(r[key] for r in data['campaigns']),
                             data['total'][key])
        json.dumps(data)

    def test_period(self):
        rows = self._rows(period_mode='month', date_from=self.win_from)
        self.assertIn('Alpha', rows)
        self.assertNotIn('Beta', rows)

    def test_domain_matches_every_figure(self):
        """The list behind a number holds as many leads as the number."""
        Account = self.Account.with_user(self.analyst)
        Lead = self.env['crm.lead'].with_user(
            self.analyst).with_context(active_test=False)
        for period in ({}, {'period_mode': 'month',
                            'date_from': '2026-06-01'}):
            data = self._report(**period)
            won = {s['key'] for s in data['stages'] if s['is_won']}

            def check(expected, **kw):
                domain = Account.get_stage_analysis_domain(**period, **kw)
                json.dumps(domain)
                self.assertEqual(Lead.search_count(domain), expected, kw)

            rows = data['campaigns'] + [
                dict(data['total'], campaign_ids=None)]
            for row in rows:
                ids = {'campaign_ids': row['campaign_ids']}
                check(row['total'], **ids)
                for bucket in ('open', 'won', 'lost', 'archived'):
                    check(row[bucket], bucket=bucket, **ids)
                for key, count in row['stages'].items():
                    check(count, stage_id=int(key), **ids,
                          bucket='won' if key in won else 'open')
                for key, count in row['lost_stages'].items():
                    check(count, bucket='lost', stage_id=int(key), **ids)
                for key, count in row['reasons'].items():
                    check(count, bucket='lost', reason_id=int(key), **ids)
                for key, count in row['reason_lost_leads'].items():
                    check(count, bucket='lost', reason_id=int(key),
                          lead_type='lead', **ids)

    # ---- Excel export ----------------------------------------------------

    def _sheets(self, **kw):
        res = self.Account.with_user(self.analyst).get_stage_analysis_xlsx(**kw)
        self.assertTrue(res['filename'].endswith('.xlsx'))
        book = load_workbook(io.BytesIO(base64.b64decode(res['content'])))
        return {ws.title: [list(r) for r in ws.iter_rows(values_only=True)]
                for ws in book}

    def _line(self, rows, label, nth=0):
        """Values after the label on its nth line, without empty cells."""
        lines = [r for r in rows if r[0] == label]
        return [v for v in lines[nth][1:] if v is not None]

    def test_export_matches_the_report(self):
        data = self._report()
        sheets = self._sheets()
        self.assertEqual(list(sheets), ['Stages', 'Lost reasons',
                                        'Lost by campaign', 'Stage when lost'])
        self.assertEqual(sheets['Stages'][0][:2], ['Campaign', 'All campaigns'])
        self.assertEqual(sheets['Stages'][1][:2], ['Leads submitted', 'All time'])
        # The first 'Campaign' line is the scope, the second the header.
        heads = self._line(sheets['Stages'], 'Campaign', 1)
        columns = {s['name']: s for s in data['stages']}
        for row in data['campaigns'] + [
                dict(data['total'], name='All campaigns')]:
            values = dict(zip(heads, self._line(sheets['Stages'], row['name'])))
            self.assertEqual(values['Leads'], row['total'])
            self.assertEqual(values['Lost'], row['lost'])
            self.assertEqual(values[self.open_stage.name],
                             row['stages'].get(str(self.open_stage.id), 0))
            self.assertIn(self.open_stage.name, columns)
        shares = dict(zip(heads, self._line(sheets['Stages'], 'Alpha', 1)))
        self.assertAlmostEqual(shares['Lost'], 2 / 5)
        self.assertEqual(self._line(sheets['Lost reasons'], 'SA Price'),
                         [2, 2, 0])
        self.assertEqual(self._line(sheets['Lost reasons'], 'No reason given'),
                         [1, 0, 1])
        # Shares run down each column here, as on the page.
        for got, want in zip(
                self._line(sheets['Lost reasons'], 'SA Price', 1),
                (2 / 3, 1, 0)):
            self.assertAlmostEqual(got, want)

    def test_export_one_campaign_and_period(self):
        key = self._rows()['Alpha']['key']
        sheets = self._sheets(campaign=key, period_mode='custom',
                              date_from='2026-06-01', date_to='2026-07-01')
        text = str(sheets)
        self.assertNotIn('Beta', text)
        self.assertNotIn('All campaigns', text)
        self.assertEqual(sheets['Stages'][1][1], '2026-06-01 to 2026-06-30')
        self.assertEqual(self._line(sheets['Stages'], 'Alpha')[0], 5)
        blank = self._sheets(campaign='0')
        self.assertEqual(list(blank), ['Stages'])
        self.assertEqual(self._line(blank['Stages'], 'Unattributed')[0], 1)

    def test_export_keeps_names_as_text(self):
        name = '=HYPERLINK("http://x.test","y")'
        self._mk_lead(self.win_from, campaign=name)
        res = self.Account.with_user(self.analyst).get_stage_analysis_xlsx()
        book = load_workbook(io.BytesIO(base64.b64decode(res['content'])))
        cells = [c for r in book['Stages'].iter_rows() for c in r
                 if c.value == name]
        self.assertTrue(cells)
        self.assertEqual({c.data_type for c in cells}, {'s'})

    def test_export_nothing(self):
        with self.assertRaises(UserError):
            self._sheets(campaign='no-such-campaign')

    def test_domain_rejects_unknown_filters(self):
        Account = self.Account.with_user(self.analyst)
        with self.assertRaises(UserError):
            Account.get_stage_analysis_domain(bucket='x')
        with self.assertRaises(UserError):
            Account.get_stage_analysis_domain(lead_type='x')

    def test_access(self):
        for user in (self.sales_mgr_a, self.sales_a):
            for method in ('get_stage_analysis', 'get_stage_analysis_domain',
                           'get_stage_analysis_xlsx'):
                with self.assertRaises(AccessError):
                    getattr(self.Account.with_user(user), method)()
        # A Meta Admin without a sales role sees counts but can't open leads.
        data = self.Account.with_user(self.admin_a).get_stage_analysis()
        self.assertFalse(data['can_open_leads'])
        self.assertFalse(data['own_leads_only'])
        data = self._report()
        self.assertTrue(data['can_open_leads'])
        self.assertFalse(data['own_leads_only'])
        own = new_test_user(
            self.env, 'sa_own', groups='base.group_user,'
            'meta_lead_ads.group_meta_admin,sales_team.group_sale_salesman')
        data = self.Account.with_user(own).get_stage_analysis()
        self.assertTrue(data['can_open_leads'])
        self.assertTrue(data['own_leads_only'])

    def test_other_company_is_left_out(self):
        self._mk_lead(self.win_from, campaign='Gamma', extra={
            'company_id': self.co_b.id, 'user_id': False, 'team_id': False})
        Account = self.Account.with_user(self.admin_a)
        names = [r['name'] for r in Account.get_stage_analysis()['campaigns']]
        self.assertNotIn('Gamma', names)
        with self.assertRaises(AccessError):
            Account.with_context(
                allowed_company_ids=[self.co_b.id]).get_stage_analysis()
