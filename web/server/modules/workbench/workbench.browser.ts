/* 数据约定 v94：网页签。Covey 推来的 settings 条目 browser（jsonb）理成页面要的形状，形状不对的字段当没有；
 * 发件 browser_op 的 payload 校验（页面在不在、谁在操作、能不能做由 Covey 和常驻浏览器定）。纯函数，单测在 scripts/browser.test.mjs。 */
import {
  BROWSER_CONTROLS,
  BROWSER_INPUTS,
  BROWSER_OP_ACTIONS,
  type BrowserControl,
  type BrowserData,
  type BrowserFrame,
  type BrowserLive,
  type BrowserOpPayload,
  type BrowserRequest,
  type BrowserSession,
} from '@shared/api.interface';
import { isObj, num, obj, str } from './workbench.util';

const SESSIONS_MAX = 16;
const REQUESTS_MAX = 8;
const EVENTS_MAX = 50;
const TEXT_MAX = 5000;
const NOTE_MAX = 500;
const URL_MAX = 2048;
const REQUEST_ID_RE = /^[0-9a-zA-Z]{1,16}$/u;
const IMAGE_ID_RE = /^[0-9a-f]{16,64}$/u;
const TOPIC_RE = /^[0-9a-f]{16,128}$/u;
const DECISIONS = ['approve', 'deny', 'done'] as const;
const DRIVES = ['free', 'harness', 'human'] as const;

const cut = (v: unknown, n: number): string => Array.from(str(v)).slice(0, n).join('');

function requestOf(v: unknown): BrowserRequest | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const id: string = str(d.id);
  if (!REQUEST_ID_RE.test(id) || (d.kind !== 'handoff' && d.kind !== 'confirm')) return null;
  return { id, kind: d.kind, reason: cut(d.reason, 300) };
}

function frameOf(v: unknown): BrowserFrame | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const id: string = str(d.image_id);
  if (!IMAGE_ID_RE.test(id)) return null;
  return { image_id: id, w: Math.max(0, Math.floor(num(d.w))), h: Math.max(0, Math.floor(num(d.h))), at: num(d.at) };
}

function sessionOf(v: unknown): BrowserSession | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const topic: string = str(d.topic_key);
  if (!TOPIC_RE.test(topic)) return null;
  const control: BrowserControl = (BROWSER_CONTROLS as readonly string[]).includes(str(d.control))
    ? (d.control as BrowserControl) : 'watching';
  const requests: BrowserRequest[] = (Array.isArray(d.requests) ? d.requests : [])
    .map(requestOf).filter((x: BrowserRequest | null): x is BrowserRequest => x !== null).slice(0, REQUESTS_MAX);
  const drive: string = str(d.drive);
  return {
    topic_key: topic,
    url: cut(d.url, URL_MAX),
    title: cut(d.title, 300),
    control,
    drive: (DRIVES as readonly string[]).includes(drive) ? (drive as BrowserSession['drive']) : 'free',
    requests,
    request: requests[0] ?? null,
    warned: d.warned === true,
    returns_in: d.warned === true && Number.isFinite(Number(d.returns_in)) ? Math.max(0, Math.floor(num(d.returns_in))) : null,
    ticket: cut(d.ticket, 64),
    ticket_expires_at: Math.max(0, Math.floor(num(d.ticket_expires_at))),
    viewers: Math.max(0, Math.floor(num(d.viewers))),
    watched: d.watched === true,
    frame: frameOf(d.frame),
  };
}

function liveOf(v: unknown): BrowserLive | null {
  if (!isObj(v)) return null;
  const d: Record<string, unknown> = obj(v);
  const port: number = Math.floor(num(d.port));
  return {
    port: port > 0 && port <= 65535 ? port : 0,
    on: d.on === true,
    host: cut(d.host, 255),
    ssh: cut(d.ssh, 400),
    origins: (Array.isArray(d.origins) ? d.origins : []).map((x: unknown) => cut(x, 300)).filter(Boolean).slice(0, 8),
  };
}

/** settings 条目 browser 的 data（v94），形状不对是 undefined */
export function browserOf(v: unknown): BrowserData | undefined {
  if (!isObj(v)) return undefined;
  const d: Record<string, unknown> = obj(v);
  const sessions: BrowserSession[] = (Array.isArray(d.sessions) ? d.sessions : [])
    .map(sessionOf).filter((x: BrowserSession | null): x is BrowserSession => x !== null).slice(0, SESSIONS_MAX);
  return { on: d.on === true, sessions, live: liveOf(d.live) };
}

/** browser_op（v94）的 payload：要 topic_key、不带 project_key；理好的 payload，或 {error} */
export function browserOpShape(payload: Record<string, unknown>, topicKey: string, projectKey: string): BrowserOpPayload | { error: string } {
  if (!topicKey || projectKey) return { error: 'browser_op 要 topic_key、不带 project_key' };
  const action: string = str(payload.action);
  if (!(BROWSER_OP_ACTIONS as readonly string[]).includes(action)) {
    return { error: `browser_op 的 action 只能是 ${BROWSER_OP_ACTIONS.join('、')}` };
  }
  const extra: string | undefined = Object.keys(payload)
    .find((k: string) => !['action', 'note', 'request', 'decision', 'events', 'takeover'].includes(k));
  if (extra) return { error: `browser_op 不认识 ${extra}` };
  const note: string = str(payload.note);
  if (Array.from(note).length > NOTE_MAX) return { error: `附言最多 ${NOTE_MAX} 字` };
  if (action === 'release') return { action, note };
  if (action === 'answer') {
    const request: string = str(payload.request);
    const decision: string = str(payload.decision);
    if (!REQUEST_ID_RE.test(request)) return { error: 'answer 要有请求编号' };
    if (!(DECISIONS as readonly string[]).includes(decision)) return { error: 'decision 只能是 approve、deny 或 done' };
    return { action, request, decision: decision as BrowserOpPayload['decision'], note };
  }
  if (action !== 'input') return { action: action as BrowserOpPayload['action'] };
  const events: unknown = payload.events;
  if (!Array.isArray(events) || !events.length || events.length > EVENTS_MAX) return { error: `events 要是 1 到 ${EVENTS_MAX} 个事件` };
  for (const e of events) {
    if (!isObj(e) || !(BROWSER_INPUTS as readonly string[]).includes(str(obj(e).type))) {
      return { error: `事件只能是 ${BROWSER_INPUTS.join('、')}` };
    }
    if (Array.from(str(obj(e).text)).length > TEXT_MAX) return { error: `一次发的字最多 ${TEXT_MAX} 个` };
  }
  return { action, events: events as BrowserOpPayload['events'], takeover: payload.takeover === true };
}
