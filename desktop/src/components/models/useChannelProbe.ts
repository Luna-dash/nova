/** Self-contained streaming channel model probe hook with AbortController cancellation. */
import { useEffect, useRef, useState } from 'react';
import type { CatalogModelSummary, ChannelCatalogSummary } from '../../api';
import { getBridgeClient, isNovaBridgeError } from '../../bridge';
import type { ChannelDraftState, FetchProbeState } from './types';

export function useChannelProbe() {
  const client = getBridgeClient();
  const [liveByChannel, setLiveByChannel] = useState<Record<string, CatalogModelSummary[]>>({});
  const [catalogOverrides, setCatalogOverrides] = useState<Record<string, ChannelCatalogSummary>>({});
  const [fetchState, setFetchState] = useState<FetchProbeState>({ status: 'idle', message: '' });
  const fetchTokenRef = useRef(0);
  const probeAbortRef = useRef<AbortController | null>(null);

  function abortActiveProbe() {
    fetchTokenRef.current += 1;
    if (probeAbortRef.current) {
      probeAbortRef.current.abort();
      probeAbortRef.current = null;
    }
  }

  function resetProbeState() {
    abortActiveProbe();
    setFetchState({ status: 'idle', message: '' });
  }

  function clearCatalogOverrides() {
    setCatalogOverrides({});
  }

  useEffect(() => () => { abortActiveProbe(); }, []);

  async function fetchChannelModels(
    cid: string,
    useDraftOverride = false,
    channelDraft?: ChannelDraftState,
  ) {
    abortActiveProbe();
    const token = fetchTokenRef.current;
    const controller = new AbortController();
    probeAbortRef.current = controller;
    setFetchState({ status: 'loading', message: '正在连接上游端点…' });
    try {
      const req: { channel?: string; base_url?: string; api_key?: string; driver?: string; connect_timeout?: number } = {};
      if (cid) req.channel = cid;
      if (useDraftOverride && channelDraft) {
        if (channelDraft.base_url) req.base_url = String(channelDraft.base_url).trim();
        if (channelDraft.api_key) req.api_key = String(channelDraft.api_key).trim();
        if (channelDraft.driver) req.driver = String(channelDraft.driver).trim();
        if (channelDraft.connect_timeout !== '' && channelDraft.connect_timeout !== undefined) {
          const num = Number(channelDraft.connect_timeout);
          if (Number.isFinite(num)) req.connect_timeout = num;
        }
      }
      let finalLive: CatalogModelSummary[] = [];
      let finalSummary: ChannelCatalogSummary | null = null;
      for await (const chunk of client.stream('models.probe_channel', req, { signal: controller.signal })) {
        if (token !== fetchTokenRef.current) return;
        if (chunk.stage === 'connecting') {
          setFetchState({ status: 'loading', message: '正在连接上游端点…' });
        } else if (chunk.stage === 'fetching') {
          setFetchState({
            status: 'loading',
            message: `正在拉取第 ${chunk.page ?? 1} 页模型目录（已发现 ${chunk.count ?? 0} 个）…`,
          });
        } else if (chunk.stage === 'done') {
          finalLive = ((chunk.live_models ?? []) as CatalogModelSummary[]).filter(
            (item) => item.last_status !== 'not_seen',
          );
          finalSummary = (chunk.catalog_summary as ChannelCatalogSummary | null) ?? null;
        }
      }
      if (token !== fetchTokenRef.current) return;
      if (cid) {
        setLiveByChannel((prev) => ({ ...prev, [cid]: finalLive }));
        if (finalSummary) {
          setCatalogOverrides((prev) => ({ ...prev, [cid]: finalSummary! }));
        }
      }
      setFetchState({
        status: 'done',
        message: finalLive.length > 0 ? `已获取 ${finalLive.length} 个在线模型` : '上游返回空模型列表，可直接手动输入添加',
      });
    } catch (e) {
      if (token !== fetchTokenRef.current) return;
      if (isNovaBridgeError(e) && e.code === 'bridge/cancelled') {
        setFetchState({ status: 'idle', message: '' });
        return;
      }
      setFetchState({ status: 'error', message: e instanceof Error ? e.message : String(e) });
    } finally {
      if (probeAbortRef.current === controller) {
        probeAbortRef.current = null;
      }
    }
  }

  return {
    liveByChannel,
    catalogOverrides,
    fetchState,
    setFetchState,
    abortActiveProbe,
    resetProbeState,
    clearCatalogOverrides,
    fetchChannelModels,
  };
}
