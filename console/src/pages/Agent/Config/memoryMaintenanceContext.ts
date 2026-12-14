import { createContext, useContext } from "react";
import type { RerankerConfig } from "@/api/types/agent";
import type {
  ReMeDiagnosticsStatus,
  ReMeRuntimeStatus,
} from "./useReMeRuntimeStatus";

export interface MemoryMaintenanceState {
  needsReindex: boolean;
  setNeedsReindex: (value: boolean) => void;
  reindexing: boolean;
  setReindexing: (value: boolean) => void;
  persistedEmbeddingFingerprint?: string;
  persistedRerankerConfig?: {
    agentId: string;
    config: RerankerConfig;
    revision?: string;
  };
  setPersistedEmbeddingFingerprint?: (value: string) => void;
  openMemorySettings: () => void;
  runtimeStatus: ReMeRuntimeStatus;
  diagnosticsStatus: ReMeDiagnosticsStatus;
  checkMemoryStatus: (includeDiagnostics?: boolean) => Promise<void>;
  rerankerExpanded: boolean;
  setRerankerExpanded: (value: boolean) => void;
  /** Increments after every successful config load, including Reset. */
  configLoadRevision: number;
  refreshConfig?: () => Promise<void>;
}

export const MemoryMaintenanceContext = createContext<MemoryMaintenanceState>({
  needsReindex: false,
  setNeedsReindex: () => {},
  reindexing: false,
  setReindexing: () => {},
  persistedEmbeddingFingerprint: undefined,
  setPersistedEmbeddingFingerprint: () => {},
  openMemorySettings: () => {},
  runtimeStatus: { type: "unknown" },
  diagnosticsStatus: { type: "unknown" },
  checkMemoryStatus: async () => {},
  rerankerExpanded: false,
  setRerankerExpanded: () => {},
  configLoadRevision: 0,
  refreshConfig: async () => {},
});

export function useMemoryMaintenance() {
  return useContext(MemoryMaintenanceContext);
}
