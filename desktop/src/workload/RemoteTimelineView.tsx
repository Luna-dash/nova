/** Remote workload timeline stream: messages, collapsible tool calls, steps, artifacts, approval & question cards. */
import { useMemo, useState, type RefObject } from 'react';
import type { Call, RunStepItem, Snapshot } from '../api';
import type { ArtifactRef } from '../components/timeline/artifactReferences';
import { formatCallSummary } from '../components/timeline/stepSummary';
import { callStateLabel, renderMessageText, stripSummaryTags } from './remoteHelpers';
import { remoteRunOutcomes } from './remoteSessionState';
import { RemoteMarkdown } from './remoteMarkdown';

function RemoteToolList({ calls }: { calls: Call[] }) {
  const [open, setOpen] = useState(false);
  if (!calls.length) return null;
  const failed = calls.some(c => c.state === 'failed');
  const running = calls.some(c => c.state === 'dispatch_intent' || c.state === 'planned');
  return (
    <div className="nv-tools">
      <button
        type="button"
        className="nv-tools-toggle"
        aria-expanded={open}
        onClick={() => setOpen(v => !v)}
      >
        <span>{open ? '▾' : '▸'} 工具调用 · {calls.length} 项</span>
        {running && <span className="nv-badge is-accent">执行中</span>}
        {failed && <span className="nv-badge is-danger">有失败</span>}
      </button>
      {open && (
        <ul className="nv-tools-list">
          {calls.map(c => {
            const summary = formatCallSummary(c);
            return (
              <li key={c.id} className={`nv-tool-row is-${c.state}`}>
                <span className="nv-tool-name">{summary.label}</span>
                {summary.detail && (
                  <span className="nv-tool-detail" title={summary.fullDetail ?? summary.detail}>
                    {summary.detail}
                  </span>
                )}
                <span className="nv-tool-state">{callStateLabel(c.state)}</span>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export interface RemoteTimelineViewProps {
  timelineRef: RefObject<HTMLDivElement | null>;
  error: string;
  snapshot: Snapshot | null;
  loadingOlder: boolean;
  callsByMsgSeq: Map<number, Call[]>;
  activeRunSteps: RunStepItem[];
  artifacts: ArtifactRef[];
  livePreview: string;
  liveThinking: string;
  busyAction: boolean;
  answerDraft: string;
  onScroll: () => void;
  onLoadOlder: () => void;
  onOpenArtifact: (ref: ArtifactRef) => void;
  onApprove: (decision: 'once' | 'session' | 'deny') => void;
  onAnswerDraftChange: (value: string) => void;
  onAnswer: (optionId?: string, optionLabel?: string) => void;
}

export function RemoteTimelineView({
  timelineRef,
  error,
  snapshot,
  loadingOlder,
  callsByMsgSeq,
  activeRunSteps,
  artifacts,
  livePreview,
  liveThinking,
  busyAction,
  answerDraft,
  onScroll,
  onLoadOlder,
  onOpenArtifact,
  onApprove,
  onAnswerDraftChange,
  onAnswer,
}: RemoteTimelineViewProps) {
  const outcomes = useMemo(
    () => remoteRunOutcomes(snapshot?.messages ?? [], snapshot?.runs ?? []),
    [snapshot?.messages, snapshot?.runs],
  );
  return (
    <div ref={timelineRef} className="nv-timeline" onScroll={onScroll}>
      {error && (
        <div role="alert" className="nv-error">
          {error}
        </div>
      )}
      {snapshot?.history?.has_more && (
        <button
          type="button"
          className="nv-btn"
          style={{ alignSelf: 'center' }}
          disabled={loadingOlder}
          onClick={onLoadOlder}
        >
          {loadingOlder ? '正在加载…' : '加载更早历史消息'}
        </button>
      )}
      {snapshot?.messages.map(msg => {
        const rawText = renderMessageText(msg.content);
        const cleanText = msg.role === 'assistant' ? stripSummaryTags(rawText) : rawText;
        const msgCalls = callsByMsgSeq.get(msg.id) ?? [];
        const outcome = outcomes.get(msg.id);
        if (!cleanText && msgCalls.length === 0 && !outcome) return null;
        return (
          <article key={msg.id} className={`nv-msg${msg.role === 'user' ? ' is-user' : ''}`}>
            <div className="nv-msg-role">
              {msg.role === 'user' ? '你' : 'NOVA'}
              {msg.interrupted && outcome !== '已中断' ? ' · 已中断' : ''}
            </div>
            {cleanText && (
              <div className="nv-msg-body">
                {msg.role === 'user' ? cleanText : <RemoteMarkdown text={cleanText} />}
              </div>
            )}
            {msgCalls.length > 0 && <RemoteToolList calls={msgCalls} />}
            {outcome && <div className="nv-badge" data-run-id={msg.run}>{outcome}</div>}
          </article>
        );
      })}
      {activeRunSteps.length > 0 && (
        <section className="nv-steps" aria-label="任务进度">
          <div className="nv-steps-head">
            任务阶段 ({activeRunSteps.filter(s => s.status === 'done').length}/{activeRunSteps.length})
          </div>
          <ol className="nv-steps-list">
            {activeRunSteps.map((st, idx) => (
              <li key={`${idx}-${st.title}`} className={`is-${st.status}`}>
                <span className="nv-step-dot">
                  {st.status === 'done' ? '✓' : st.status === 'in_progress' ? '●' : st.status === 'failed' ? '×' : '○'}
                </span>
                <span>{st.title}</span>
              </li>
            ))}
          </ol>
        </section>
      )}
      {artifacts.length > 0 && (
        <section className="nv-artifacts" aria-label="工作产物">
          <div className="nv-steps-head">工作产物 ({artifacts.length})</div>
          <div className="nv-row" style={{ flexWrap: 'wrap' }}>
            {artifacts.map(art => (
              <button
                key={`${art.call}-${art.index}`}
                type="button"
                className="nv-btn"
                onClick={() => onOpenArtifact(art)}
              >
                📄 {art.title}
              </button>
            ))}
          </div>
        </section>
      )}
      {snapshot?.busy && (livePreview || liveThinking) && (
        <article className="nv-msg">
          <div className="nv-msg-role">NOVA · 实时生成中</div>
          {liveThinking && (
            <details className="nv-thinking" open={!livePreview}>
              <summary>思考过程</summary>
              <pre>{liveThinking}</pre>
            </details>
          )}
          {livePreview && (
            <div className="nv-msg-body">
              <RemoteMarkdown text={livePreview} />
            </div>
          )}
        </article>
      )}
      {snapshot?.approval && snapshot.approval.decision == null && (
        <section className="nv-card is-warn nv-approval" aria-label="待确认审批">
          <strong>{snapshot.approval.display?.title || `请求审批：${snapshot.approval.snapshot.tool}`}</strong>
          {snapshot.approval.display?.why && <p style={{ margin: 0 }}>{snapshot.approval.display.why}</p>}
          {snapshot.approval.display?.consequence && (
            <p style={{ margin: 0, fontSize: '12.5px', color: 'var(--nv-ink-soft)' }}>
              影响：{snapshot.approval.display.consequence}
            </p>
          )}
          {snapshot.approval.display?.detail_text && (
            <details className="nv-thinking">
              <summary>{snapshot.approval.display.detail_label || '查看详情'}</summary>
              <pre>{snapshot.approval.display.detail_text}</pre>
            </details>
          )}
          <div className="nv-row" style={{ flexWrap: 'wrap' }}>
            <button type="button" className="nv-btn is-primary" disabled={busyAction} onClick={() => onApprove('once')}>
              仅允许本次
            </button>
            {snapshot.approval.session_grant_key && (
              <button type="button" className="nv-btn" disabled={busyAction} onClick={() => onApprove('session')}>
                本会话允许
              </button>
            )}
            <button type="button" className="nv-btn is-danger" disabled={busyAction} onClick={() => onApprove('deny')}>
              拒绝
            </button>
          </div>
        </section>
      )}
      {snapshot?.question && !(snapshot.question as { answered?: boolean }).answered && (
        <section className="nv-card is-warn nv-question" aria-label="等待回复">
          <strong>NOVA 提问</strong>
          <p style={{ margin: 0 }}>{snapshot.question.text}</p>
          {snapshot.question.options.length > 0 && (
            <div className="nv-row" style={{ flexWrap: 'wrap' }}>
              {snapshot.question.options.map(opt => (
                <button
                  key={opt.id}
                  type="button"
                  className="nv-btn nv-q-opt"
                  disabled={busyAction}
                  onClick={() => onAnswer(opt.id, opt.label)}
                >
                  {opt.label}
                </button>
              ))}
            </div>
          )}
          <div className="nv-row">
            <input
              className="nv-input"
              style={{ flex: 1 }}
              placeholder="输入自定义回复…"
              value={answerDraft}
              onChange={e => onAnswerDraftChange(e.target.value)}
              onKeyDown={e => {
                if (e.key === 'Enter' && answerDraft.trim()) {
                  e.preventDefault();
                  onAnswer();
                }
              }}
            />
            <button type="button" className="nv-btn is-primary" disabled={busyAction || !answerDraft.trim()} onClick={() => onAnswer()}>
              提交回复
            </button>
          </div>
        </section>
      )}
    </div>
  );
}
