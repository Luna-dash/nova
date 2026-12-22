/** Shared frontend DomainStore singletons for push-synchronized NOVA Bridge domains. */
import type {
  AutomationData,
  CredentialStatus,
  ModelSettings,
  NovaLinkStatus,
  SubagentScenariosState,
  WebSearchConfig,
} from '../api';
import type {
  ExtensionsListOutput,
  ModelSyncConfigView,
  ModelsState,
  RuntimeStateOutput,
  StorageStateOutput,
} from '../generated/bridgeContract';
import { DomainStore } from './domainStore';
import { getBridgeClient } from './index';

let modelsStore: DomainStore<ModelsState> | null = null;
let credentialsStore: DomainStore<CredentialStatus> | null = null;
let runtimeStore: DomainStore<RuntimeStateOutput> | null = null;
let modelSyncStore: DomainStore<ModelSyncConfigView> | null = null;
let automationStore: DomainStore<AutomationData> | null = null;
let novalinkStore: DomainStore<NovaLinkStatus> | null = null;
let webSearchStore: DomainStore<WebSearchConfig> | null = null;
let subagentScenariosStore: DomainStore<SubagentScenariosState> | null = null;
let extensionsStore: DomainStore<ExtensionsListOutput> | null = null;
let storageStore: DomainStore<StorageStateOutput> | null = null;

export function getModelsStore(): DomainStore<ModelsState> {
  if (!modelsStore) {
    const client = getBridgeClient();
    modelsStore = new DomainStore<ModelsState>({
      topics: ['models'],
      transport: client.transport,
      getRevision: view => view.revision,
      fetchView: (signal, background) => client.call('models.get_state', {}, { signal, background }),
    });
  }
  return modelsStore;
}

export function getCredentialsStore(): DomainStore<CredentialStatus> {
  if (!credentialsStore) {
    const client = getBridgeClient();
    credentialsStore = new DomainStore<CredentialStatus>({
      topics: ['credentials'],
      transport: client.transport,
      fetchView: async (signal, background) =>
        (await client.call('credentials.status', {}, { signal, background })) as unknown as CredentialStatus,
    });
  }
  return credentialsStore;
}

export function getRuntimeStore(): DomainStore<RuntimeStateOutput> {
  if (!runtimeStore) {
    const client = getBridgeClient();
    runtimeStore = new DomainStore<RuntimeStateOutput>({
      topics: ['runtime'],
      transport: client.transport,
      fetchView: (signal, background) => client.call('runtime.get_options', {}, { signal, background }),
    });
  }
  return runtimeStore;
}

export function getModelSyncStore(): DomainStore<ModelSyncConfigView> {
  if (!modelSyncStore) {
    const client = getBridgeClient();
    modelSyncStore = new DomainStore<ModelSyncConfigView>({
      topics: ['model_sync'],
      transport: client.transport,
      fetchView: (signal, background) => client.call('model_sync.get_config', {}, { signal, background }),
    });
  }
  return modelSyncStore;
}

export function getAutomationStore(): DomainStore<AutomationData> {
  if (!automationStore) {
    const client = getBridgeClient();
    automationStore = new DomainStore<AutomationData>({
      topics: ['automation'],
      transport: client.transport,
      fetchView: async (signal, background) =>
        (await client.call('automation.list', {}, { signal, background })) as unknown as AutomationData,
    });
  }
  return automationStore;
}

export function getNovaLinkStore(): DomainStore<NovaLinkStatus> {
  if (!novalinkStore) {
    const client = getBridgeClient();
    novalinkStore = new DomainStore<NovaLinkStatus>({
      topics: ['novalink'],
      transport: client.transport,
      fetchView: async (signal, background) =>
        (await client.call('novalink.command', { action: 'status' }, { signal, background })) as unknown as NovaLinkStatus,
    });
  }
  return novalinkStore;
}

export function getWebSearchStore(): DomainStore<WebSearchConfig> {
  if (!webSearchStore) {
    const client = getBridgeClient();
    webSearchStore = new DomainStore<WebSearchConfig>({
      topics: ['web_search'],
      transport: client.transport,
      fetchView: async (signal, background) =>
        (await client.call('web_search.get_config', {}, { signal, background })) as unknown as WebSearchConfig,
    });
  }
  return webSearchStore;
}

export function getSubagentScenariosStore(): DomainStore<SubagentScenariosState> {
  if (!subagentScenariosStore) {
    const client = getBridgeClient();
    subagentScenariosStore = new DomainStore<SubagentScenariosState>({
      topics: ['subagent_scenarios'],
      transport: client.transport,
      fetchView: async (signal, background) =>
        (await client.call('subagent_scenarios.get_state', {}, { signal, background })) as unknown as SubagentScenariosState,
    });
  }
  return subagentScenariosStore;
}

export function getExtensionsStore(): DomainStore<ExtensionsListOutput> {
  if (!extensionsStore) {
    const client = getBridgeClient();
    extensionsStore = new DomainStore<ExtensionsListOutput>({
      topics: ['extensions'],
      transport: client.transport,
      fetchView: (signal, background) => client.call('extensions.list', {}, { signal, background }),
    });
  }
  return extensionsStore;
}

export function getStorageStore(): DomainStore<StorageStateOutput> {
  if (!storageStore) {
    const client = getBridgeClient();
    storageStore = new DomainStore<StorageStateOutput>({
      topics: ['storage'],
      transport: client.transport,
      fetchView: (signal, background) => client.call('storage.get_state', {}, { signal, background }),
    });
  }
  return storageStore;
}

/** Derive the legacy ModelSettings menu view from authoritative ModelsState (zero extra RPC). */
export function modelsStateToModelSettings(state: ModelsState | null): ModelSettings | null {
  if (!state) return null;
  return {
    default_profile: state.default_profile,
    session_models: [...state.session_pool],
    models: state.profiles.map(p => ({
      id: p.id,
      model: p.model_id,
      channel: p.channel,
      protocol: p.protocol,
      efforts: [...p.efforts],
      default_effort: p.default_effort,
    })),
  };
}

/** Reset singleton stores (for unit tests switching MemoryTransport). */
export function resetDomainStoresForTesting(): void {
  modelsStore?.dispose();
  credentialsStore?.dispose();
  runtimeStore?.dispose();
  modelSyncStore?.dispose();
  automationStore?.dispose();
  novalinkStore?.dispose();
  webSearchStore?.dispose();
  subagentScenariosStore?.dispose();
  extensionsStore?.dispose();
  storageStore?.dispose();
  modelsStore = null;
  credentialsStore = null;
  runtimeStore = null;
  modelSyncStore = null;
  automationStore = null;
  novalinkStore = null;
  webSearchStore = null;
  subagentScenariosStore = null;
  extensionsStore = null;
  storageStore = null;
}
