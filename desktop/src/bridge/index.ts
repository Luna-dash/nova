/** Singleton desktop NOVA Bridge v2 client bootstrap + testing override seam. */
import { createNovaClient, type NovaClient } from './client';
import { DesktopStdioTransport } from './desktopTransport';
import { DevHttpBridgeTransport } from './devHttpTransport';
import { isDesktopHost } from './nativeHost';
import type { BridgeTransport } from './transport';

declare const __NOVA_DEV_BRIDGE__: boolean | undefined;

export {
  NovaBridgeError,
  isNovaBridgeError,
  isNovaErrorShape,
  toNovaBridgeError,
  type BridgeCallOptions,
  type BridgeConnectionState,
  type BridgeEventEnvelope,
  type BridgeResyncNotice,
  type BridgeSubscriptionHandlers,
  type BridgeSurface,
  type BridgeTransport,
  type NovaErrorPayload,
} from './transport';
export { createNovaClient, type NovaClient, type NovaClientOptions } from './client';
export { DesktopStdioTransport } from './desktopTransport';
export { DevHttpBridgeTransport } from './devHttpTransport';
export { MemoryTransport } from './memoryTransport';
export { DomainStore, useDomainStore, type DomainStoreOptions, type DomainStoreSnapshot } from './domainStore';
export { FeaturePluginRegistry, PluginErrorBoundary, type NovaFeaturePlugin } from './featureRegistry';
export { isDesktopHost, pickDirectory, pickImages, subscribeNativeFileDrop } from './nativeHost';

let activeClient: NovaClient | null = null;
let fatalListener: ((reason: string) => void) | null = null;

export function setDesktopFatalCloseHandler(handler: ((reason: string) => void) | null): void {
  fatalListener = handler;
}

export function getBridgeClient(): NovaClient {
  if (!activeClient) {
    const useDevBridge =
      typeof __NOVA_DEV_BRIDGE__ !== 'undefined' && __NOVA_DEV_BRIDGE__ === true && !isDesktopHost();
    const transport: BridgeTransport = useDevBridge
      ? new DevHttpBridgeTransport({ onFatalClosed: reason => fatalListener?.(reason) })
      : new DesktopStdioTransport({ onFatalClosed: reason => fatalListener?.(reason) });
    activeClient = createNovaClient(transport);
  }
  return activeClient;
}

export function setBridgeClientForTesting(clientOrTransport: NovaClient | BridgeTransport | null): void {
  if (clientOrTransport === null) {
    activeClient = null;
  } else if ('transport' in clientOrTransport) {
    activeClient = clientOrTransport;
  } else {
    activeClient = createNovaClient(clientOrTransport);
  }
}
