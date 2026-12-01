// src/pages/Scheduled/Scheduled.jsx
//
// Scheduled reports — layout phase.
//
// The table and the history section are deliberately empty rather than seeded
// with example schedules. An invented row here would be worse than elsewhere:
// a schedule that appears to exist implies reports are being emailed to someone,
// and nobody would check. The empty state says plainly that none are configured.
//
// The create dialog is a layout stub; it does not persist anything yet.

import React from 'react'
import { MdAdd, MdHistory } from 'react-icons/md'
import {
  PageHeader, DataTable, Dialog, FormRow, FormGroup, Pending,
} from '../../components/Common'

const FREQUENCIES = [
  { value: 'daily', label: 'Daily' },
  { value: 'weekly', label: 'Weekly' },
  { value: 'monthly', label: 'Monthly' },
]

const REPORT_TYPES = [
  { value: 'dgr', label: 'Daily Generation Report' },
  { value: 'analytics', label: 'Analytics Summary' },
  { value: 'inverter', label: 'Inverter Performance' },
  { value: 'weather', label: 'Weather Station' },
]

const SCHEDULE_COLUMNS = [
  { key: 'name', label: 'Report Name' },
  { key: 'type', label: 'Type' },
  { key: 'frequency', label: 'Frequency' },
  { key: 'recipients', label: 'Recipients' },
  { key: 'next_run', label: 'Next Run' },
  { key: 'status', label: 'Status' },
  { key: 'actions', label: 'Actions' },
]

export default function Scheduled() {
  const [open, setOpen] = React.useState(false)
  const [form, setForm] = React.useState({
    name: '', type: 'dgr', frequency: 'daily', time: '06:00', recipients: '',
  })

  const set = (k) => (e) => setForm(f => ({ ...f, [k]: e.target.value }))

  return (
    <>
      <PageHeader
        title="Scheduled Reports"
        subtitle="Reports generated and emailed on a timetable"
      >
        <span className="status-pill pill-amber">Layout only</span>
        <button className="btn btn-success btn-sm" onClick={() => setOpen(true)}>
          <MdAdd className="text-base" /> Create Schedule
        </button>
      </PageHeader>

      {/* ── Schedules ───────────────────────────────────────────────────── */}
      <div className="card mb-3">
        <div className="card-title">Schedules</div>
        <DataTable
          columns={SCHEDULE_COLUMNS}
          rows={[]}
          emptyMsg="No schedules configured. Create one to have a report generated and sent automatically."
        />
      </div>

      {/* ── History ─────────────────────────────────────────────────────── */}
      <div className="card">
        <div className="card-title">
          <MdHistory className="text-[13px]" /> Execution History
        </div>
        <Pending
          icon="▤"
          height="h-48"
          label="Run history"
          note="Every run with its outcome, duration, row count and recipients. Populated once schedules exist and the scheduler has run."
        />
      </div>

      {/* ── Create dialog ───────────────────────────────────────────────── */}
      <Dialog
        open={open}
        title="Create Schedule"
        onClose={() => setOpen(false)}
        footer={
          <>
            <button className="btn btn-outline btn-sm" onClick={() => setOpen(false)}>
              Cancel
            </button>
            <button className="btn btn-success btn-sm" disabled>
              Save
            </button>
          </>
        }
      >
        <FormRow className="mb-2.5">
          <FormGroup label="Report Name">
            <input
              className="form-control"
              placeholder="e.g. Morning DGR"
              value={form.name}
              onChange={set('name')}
            />
          </FormGroup>
        </FormRow>

        <FormRow className="mb-2.5">
          <FormGroup label="Report Type">
            <select className="form-control" value={form.type} onChange={set('type')}>
              {REPORT_TYPES.map(r => (
                <option key={r.value} value={r.value}>{r.label}</option>
              ))}
            </select>
          </FormGroup>
          <FormGroup label="Frequency">
            <select className="form-control" value={form.frequency} onChange={set('frequency')}>
              {FREQUENCIES.map(f => (
                <option key={f.value} value={f.value}>{f.label}</option>
              ))}
            </select>
          </FormGroup>
          <FormGroup label="Run At">
            <input type="time" className="form-control" value={form.time} onChange={set('time')} />
          </FormGroup>
        </FormRow>

        <FormRow>
          <FormGroup label="Recipients">
            <input
              className="form-control"
              placeholder="comma-separated email addresses"
              value={form.recipients}
              onChange={set('recipients')}
            />
          </FormGroup>
        </FormRow>

        <p className="mt-3 text-[11px] text-ge-text3">
          Saving is disabled until the scheduling endpoint and the mail settings
          are in place. Nothing typed here is stored yet.
        </p>
      </Dialog>
    </>
  )
}
