# Meta Lead Ads Integration for Odoo — © 2026 CoreSys Builders. All rights reserved.
# Licensed under the Odoo Proprietary License v1.0 (OPL-1).
# Unauthorized copying, redistribution, or resale of this software, in whole or in
# part, via any medium, is strictly prohibited and constitutes a license violation.
# OPL-1: https://www.odoo.com/documentation/18.0/legal/licenses.html#odoo-apps

# Stage analysis: where the leads of each campaign stand in the pipeline, and
# why the lost ones were lost. Read-only, Meta Admins only.
#
# Unlike the dashboard, this report includes archived leads, since Odoo
# archives a lead when it is marked lost. Every lead falls in one bucket:
#
#   lost      archived with probability 0. Odoo sets that probability on every
#             archive, so a lead archived without a reason counts here too.
#   won       in a won stage and not lost.
#   open      active, in any other stage.
#   archived  archived with a probability left on it (SQL or import only).
import base64
import io

from dateutil.relativedelta import relativedelta

from odoo import _, api, fields, models
from odoo.exceptions import AccessError, UserError
from odoo.tools.misc import xlsxwriter

_LOST = [('active', '=', False), ('probability', '<=', 0)]
_NOT_LOST = ['|', ('active', '=', True), ('probability', '>', 0)]

_BUCKETS = ('all', 'open', 'won', 'lost', 'archived')
_LEAD_TYPES = ('lead', 'opportunity')


class MetaStageAnalysis(models.Model):
    # Extends meta.account to reuse its ACL, like the dashboard.
    _inherit = 'meta.account'

    # ------------------------------------------------------------------ #
    # Public entry points.
    # ------------------------------------------------------------------ #
    @api.model
    def get_stage_analysis(self, date_from=None, date_to=None,
                           period_mode='all'):
        """Return the per-campaign stage and lost-reason report.

        Leads are dated like on the dashboard (_lead_window) and limited to
        the companies selected in the switcher, plus leads with no company.
        Column keys are record ids as strings, '0' for no stage / no reason.
        A campaign's key is its Meta ID, '0' for leads without one.
        """
        self._check_stage_analysis_access()
        # Read both before sudo, which would bypass the user's own rights.
        company_ids = self.env.companies.ids
        can_open = self.env['crm.lead'].has_access('read')
        own_only = can_open and not self.env.user.has_group(
            'sales_team.group_sale_salesman_all_leads')
        self = self.sudo().with_context(active_test=False)

        meta, win = self._stage_analysis_window(
            company_ids, date_from, date_to, period_mode)
        Lead = self.env['crm.lead']
        rows = {}
        total = self._stage_analysis_new_row()
        stages = self.env['crm.stage']
        reasons = self.env['crm.lost.reason']

        def _targets(gid):
            key = gid.strip() if gid and gid.strip() else None
            row = rows.setdefault(key, self._stage_analysis_new_row())
            if gid not in row['campaign_ids']:
                row['campaign_ids'].append(gid)
            return row, total

        def _add(counts, key, count):
            counts[key] = counts.get(key, 0) + count

        for gid, active, stage, count in Lead._read_group(
                win + _NOT_LOST,
                ['meta_campaign_id', 'active', 'stage_id'], ['__count']):
            if stage.is_won:
                bucket = 'won'
            else:
                bucket = 'open' if active else 'archived'
            for row in _targets(gid):
                row['total'] += count
                row[bucket] += count
                if bucket != 'archived':
                    _add(row['stages'], str(stage.id or 0), count)
            if bucket != 'archived':
                stages |= stage

        for gid, lead_type, stage, reason, count in Lead._read_group(
                win + _LOST,
                ['meta_campaign_id', 'type', 'stage_id', 'lost_reason_id'],
                ['__count']):
            slot = 'lost_leads' if lead_type == 'lead' else 'lost_opps'
            reason_key = str(reason.id or 0)
            for row in _targets(gid):
                row['total'] += count
                row['lost'] += count
                row[slot] += count
                _add(row['lost_stages'], str(stage.id or 0), count)
                _add(row['reasons'], reason_key, count)
                _add(row['reason_' + slot], reason_key, count)
            stages |= stage
            reasons |= reason

        # Shared won stages are listed even when empty: "0 won" is a result.
        stages |= self.env['crm.stage'].search(
            [('is_won', '=', True), ('team_id', '=', False)])

        return {
            'can_open_leads': can_open,
            # The figures cover every lead; this user's lists do not.
            'own_leads_only': own_only,
            'stages': self._stage_analysis_stage_columns(stages, total),
            'reasons': self._stage_analysis_reason_columns(reasons, total),
            'campaigns': self._stage_analysis_label_rows(meta, rows),
            'total': total,
        }

    @api.model
    def get_stage_analysis_domain(self, date_from=None, date_to=None,
                                  period_mode='all', campaign_ids=None,
                                  bucket='all', stage_id=None, reason_id=None,
                                  lead_type=None):
        """Return the crm.lead domain behind one figure of the report.

        Only a domain is returned: the list opens with the user's own CRM
        rights. For campaign_ids, stage_id and reason_id, None means any.
        A stage or reason of 0 means none is set. The list has to be opened
        with active_test off to show lost leads.
        """
        self._check_stage_analysis_access()
        if bucket not in _BUCKETS or (
                lead_type is not None and lead_type not in _LEAD_TYPES):
            raise UserError(_("Unknown filter."))
        domain = self._stage_analysis_window(
            self.env.companies.ids, date_from, date_to, period_mode)[1]
        if campaign_ids is not None:
            domain += [('meta_campaign_id', 'in',
                        [str(gid) if gid else gid for gid in campaign_ids])]
        won_ids = self.env['crm.stage'].sudo().search(
            [('is_won', '=', True)]).ids
        if bucket == 'lost':
            domain += _LOST
        elif bucket == 'won':
            domain += _NOT_LOST + [('stage_id', 'in', won_ids)]
        elif bucket == 'open':
            domain += [('active', '=', True), ('stage_id', 'not in', won_ids)]
        elif bucket == 'archived':
            domain += [('active', '=', False), ('probability', '>', 0),
                       ('stage_id', 'not in', won_ids)]
        if stage_id is not None:
            domain += [('stage_id', '=', int(stage_id) or False)]
        if reason_id is not None:
            domain += [('lost_reason_id', '=', int(reason_id) or False)]
        if lead_type is not None:
            domain += [('type', '=', lead_type)]
        return domain

    @api.model
    def get_stage_analysis_xlsx(self, date_from=None, date_to=None,
                                period_mode='all', campaign=None):
        """Return the report as an Excel file: {'filename', 'content'}, the
        content in base64. ``campaign`` is a campaign key, None for all.

        Built from get_stage_analysis, so it has the same access check and
        company scope, and holds counts only, no lead details.
        """
        data = self.get_stage_analysis(date_from, date_to, period_mode)
        rows, total = data['campaigns'], data['total']
        total['name'] = _("All campaigns")
        scope = total['name']
        if campaign is not None:
            rows = [r for r in rows if r['key'] == campaign]
            total = rows[0] if rows else None
            scope = total and total['name']
        if not total or not total['total']:
            raise UserError(_("There are no leads to export."))
        info = [
            (_("Campaign"), scope),
            (_("Leads submitted"), self._stage_analysis_period_label(
                date_from, date_to, period_mode)),
            (_("Exported on"), fields.Datetime.context_timestamp(
                self, fields.Datetime.now()).strftime('%Y-%m-%d %H:%M')),
        ]
        table_rows = rows if campaign is not None else rows + [total]
        content = self._stage_analysis_workbook(data, table_rows, total, info)
        return {
            'filename': 'stage-analysis-%s.xlsx' % fields.Date.to_string(
                fields.Date.context_today(self)),
            'content': base64.b64encode(content).decode(),
        }

    # ------------------------------------------------------------------ #
    # Excel file.
    # ------------------------------------------------------------------ #
    @api.model
    def _stage_analysis_period_label(self, date_from, date_to, period_mode):
        if period_mode == 'all':
            return _("All time")
        d_from, d_to, _bucket = self._dashboard_window(
            date_from, date_to, period_mode)
        # The window excludes its end; people read a range as inclusive.
        return _("%(start)s to %(end)s",
                 start=fields.Date.to_string(d_from.date()),
                 end=fields.Date.to_string(
                     (d_to - relativedelta(days=1)).date()))

    @api.model
    def _stage_analysis_workbook(self, data, rows, total, info):
        """One sheet per table of the page, each with the counts first and
        the same table as percentages below. Those are shares of the
        row's total, or of each column's total on the reasons sheet, as on
        the page."""
        stages = [s for s in data['stages']
                  if s['is_won'] or total['stages'].get(s['key'])]
        lost_stages = [s for s in data['stages']
                       if total['lost_stages'].get(s['key'])]
        reasons = [r for r in data['reasons']
                   if total['reasons'].get(r['key'])]
        archived = [_("Archived")] if total['archived'] else []
        lost_rows = [r for r in rows if r['lost']]
        lost_heads = [_("Lost leads"), _("Lost opportunities")]

        def lost_table(columns, field):
            return (
                [_("Campaign"), _("Total lost")] + lost_heads
                + [c['name'] for c in columns],
                [(r['name'], r['lost'],
                  [r['lost_leads'], r['lost_opps']]
                  + [r[field].get(c['key'], 0) for c in columns])
                 for r in lost_rows],
                _("Share of the campaign's lost leads"))

        sheets = [(_("Stages"), (
            [_("Campaign"), _("Leads")] + [s['name'] for s in stages]
            + archived + [_("Lost")],
            [(r['name'], r['total'],
              [r['stages'].get(s['key'], 0) for s in stages]
              + ([r['archived']] if archived else []) + [r['lost']])
             for r in rows],
            _("Share of the campaign's leads")))]
        reason_title = _("Lost reasons")
        reason_totals = [total['lost'], total['lost_leads'], total['lost_opps']]
        if total['lost']:
            sheets += [
                (reason_title, (
                    [_("Lost reason"), _("Total lost")] + lost_heads,
                    [(r['name'], total['reasons'][r['key']],
                      [total['reason_lost_leads'].get(r['key'], 0),
                       total['reason_lost_opps'].get(r['key'], 0)])
                     for r in reasons],
                    _("Share of each column"))),
                (_("Lost by campaign"), lost_table(reasons, 'reasons')),
                (_("Stage when lost"),
                 lost_table(lost_stages, 'lost_stages')),
            ]

        output = io.BytesIO()
        # Campaign names come from Meta: never let one become a formula.
        workbook = xlsxwriter.Workbook(output, {
            'in_memory': True, 'strings_to_formulas': False,
            'strings_to_urls': False})
        bold = workbook.add_format({'bold': True})
        head = workbook.add_format({
            'bold': True, 'text_wrap': True, 'valign': 'top',
            'bg_color': '#E4EEFC', 'font_color': '#06152C', 'bottom': 1})
        percent = workbook.add_format({'num_format': '0%'})
        for title, (headers, table, share_title) in sheets:
            # Excel refuses these characters and names over 31 characters;
            # a translation could bring either.
            name = ''.join(c for c in title if c not in "[]:*?/\\'")[:31]
            sheet = workbook.add_worksheet(name)
            sheet.set_column(0, 0, 38)
            sheet.set_column(1, len(headers) - 1, 14)
            line = 0
            for label, value in info:
                sheet.write_string(line, 0, label, bold)
                sheet.write_string(line, 1, value)
                line += 1
            line += 1
            for as_share in (False, True):
                if as_share:
                    sheet.write_string(line, 0, share_title, bold)
                    line += 1
                for col, header in enumerate(headers):
                    sheet.write_string(line, col, header, head)
                line += 1
                for label, base, counts in table:
                    sheet.write_string(line, 0, label)
                    for col, count in enumerate([base] + counts, start=1):
                        if not as_share:
                            sheet.write_number(line, col, count)
                        elif title == reason_title:
                            whole = reason_totals[col - 1]
                            sheet.write_number(
                                line, col, count / whole if whole else 0,
                                percent)
                        elif col == 1:
                            sheet.write_number(line, col, count)
                        else:
                            sheet.write_number(
                                line, col, count / base, percent)
                    line += 1
                line += 1
        workbook.close()
        return output.getvalue()

    # ------------------------------------------------------------------ #
    # Helpers.
    # ------------------------------------------------------------------ #
    @api.model
    def _check_stage_analysis_access(self):
        # A menu groups= does not stop a direct RPC call.
        if not self.env.user.has_group('meta_lead_ads.group_meta_admin'):
            raise AccessError(_("Meta Admin access required."))

    @api.model
    def _stage_analysis_window(self, company_ids, date_from, date_to,
                               period_mode):
        """Return (all Meta leads in scope, the ones of the period), as
        domains with string dates so they can be sent to the client."""
        meta = [('meta_leadgen_id', '!=', False),
                ('company_id', 'in', company_ids + [False])]
        if period_mode == 'all':
            return meta, list(meta)
        d_from, d_to, _bucket = self._dashboard_window(
            date_from, date_to, period_mode)
        return meta, self._lead_window(
            meta, fields.Datetime.to_string(d_from),
            fields.Datetime.to_string(d_to))

    @api.model
    def _stage_analysis_new_row(self):
        return {
            'campaign_ids': [],
            'total': 0, 'open': 0, 'won': 0, 'lost': 0, 'archived': 0,
            'lost_leads': 0, 'lost_opps': 0,
            'stages': {}, 'lost_stages': {}, 'reasons': {},
            'reason_lost_leads': {}, 'reason_lost_opps': {},
        }

    @api.model
    def _stage_analysis_stage_columns(self, stages, total):
        """Stages in pipeline order, 'No stage' last."""
        columns = [{'key': str(stage.id), 'name': stage.name,
                    'is_won': bool(stage.is_won)}
                   for stage in stages.sorted()]
        if '0' in total['stages'] or '0' in total['lost_stages']:
            columns.append({'key': '0', 'name': _("No stage"),
                            'is_won': False})
        return columns

    @api.model
    def _stage_analysis_reason_columns(self, reasons, total):
        """Lost reasons, most frequent first, 'No reason given' last."""
        columns = [{'key': str(reason.id), 'name': reason.name}
                   for reason in reasons.sorted(
                       lambda r: (-total['reasons'][str(r.id)], r.name))]
        if '0' in total['reasons']:
            columns.append({'key': '0', 'name': _("No reason given")})
        return columns

    @api.model
    def _stage_analysis_label_rows(self, meta, rows):
        """Campaign rows, largest first, labelled like on the dashboard."""
        ids = [gid for key, row in rows.items() if key is not None
               for gid in row['campaign_ids']]
        names = self._dashboard_id_labels(
            meta, 'meta_campaign_id', 'meta_campaign_name', ids)
        result = []
        for key, row in rows.items():
            row.update(_gid=key, key=key or '0',
                       name=names.get(key) or False)
            result.append(row)
        result.sort(key=lambda r: r['total'], reverse=True)
        return self._dashboard_suffix_labels(result)
