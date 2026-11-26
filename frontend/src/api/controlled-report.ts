import { request } from './client'

export type AnyRecord = Record<string, any>

async function postJson(path: string, body: AnyRecord = {}): Promise<AnyRecord> {
  const response = await request(path, { method: 'POST', body: JSON.stringify(body) })
  return (await response.json()) as AnyRecord
}

async function getJson(path: string): Promise<AnyRecord> {
  const response = await request(path)
  return (await response.json()) as AnyRecord
}

export const controlledReportApi = {
  context: () => getJson('/api/controlled-reports/context'),
  seed: () => postJson('/api/controlled-reports/scenario/seed'),
  listGrants: () => getJson('/api/report_dist/grants'),
  createGrant: (body: AnyRecord) => postJson('/api/report_dist/grants', body),
  revokeGrant: (body: AnyRecord) => postJson('/api/report_dist/grants/revoke', body),
  catalog: (reportCode: string) =>
    getJson(`/api/report_gen/chapter-catalog?report_code=${encodeURIComponent(reportCode)}`),
  selectChapters: (reportCode: string, chapters: string[]) =>
    postJson(`/api/report_gen/${encodeURIComponent(reportCode)}/select-chapters`, { chapters }),
  buildVersion: (reportCode: string, chapters: string[]) =>
    postJson(`/api/report_gen/${encodeURIComponent(reportCode)}/build-version`, { chapters }),
  preview: (body: AnyRecord) => postJson('/api/report_dist/preview', body),
  dispatch: (body: AnyRecord) => postJson('/api/report_dist/dispatch', body),
  copies: () => getJson('/api/report_dist/copies'),
  copy: (copyId: string | number) => getJson(`/api/report_dist/copies/${copyId}`),
  claim: (copyId: string | number, body: AnyRecord = {}) =>
    postJson(`/api/report_dist/copies/${copyId}/claim`, body),
  send: (copyId: string | number, body: AnyRecord = {}) =>
    postJson(`/api/report_dist/copies/${copyId}/send`, body),
  process: (copyId: string | number, body: AnyRecord = {}) =>
    postJson(`/api/report_dist/copies/${copyId}/process`, body),
  withhold: (copyId: string | number, body: AnyRecord = {}) =>
    postJson(`/api/report_dist/copies/${copyId}/withhold`, body),
  confirm: (copyId: string | number, body: AnyRecord = {}) =>
    postJson(`/api/report_dist/copies/${copyId}/confirm`, body),
  verify: (body: AnyRecord) => postJson('/api/report_dist/receipts/verify', body),
}
