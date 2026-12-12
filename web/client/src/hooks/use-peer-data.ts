import { useQuery } from '@tanstack/react-query';
import type { SettingsResponse } from '@shared/api.interface';
import { fetchAllPeerSettings } from '@client/src/api/workbench';
import { peersOfMe, type PeerInfo } from '@client/src/api/peer';
import { usePaneActive } from '@client/src/lib/keepAlive';
import { KEEP_MS, quietWhenHidden } from './query-shared';
import { useMe } from './use-snapshot';

export const ME_KEY = ['me'] as const;
export const PEER_SETTINGS_KEY = ['peer-settings'] as const;

export const usePeers = (): PeerInfo[] => {
  const { data: me } = useMe();
  return peersOfMe(me);
};

export const usePeerSettings = () => {
  const peers = usePeers();
  const active: boolean = usePaneActive();
  const peerKey = peers.map((p) => p.url).join(',');
  return useQuery<Record<string, SettingsResponse | null>>({
    queryKey: [...PEER_SETTINGS_KEY, peerKey],
    queryFn: fetchAllPeerSettings,
    enabled: peers.length > 0,
    staleTime: 30_000,
    refetchOnWindowFocus: false,
    refetchInterval: active ? 60000 : false,
    gcTime: KEEP_MS,
    ...quietWhenHidden(active),
  });
};
