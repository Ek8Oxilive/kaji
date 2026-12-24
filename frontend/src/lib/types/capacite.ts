/** Types de la prévision de capacité : remplissage des stockages et RAM si un nœud tombe (lecture seule). */

export type StorageForecastStatus = "full" | "filling" | "irregular" | "stable" | "insufficient" | "unreadable" | "inactive";

export interface StorageForecast {
  storage: string;
  node: string | null;          // null : stockage partagé
  shared: boolean;
  used: number | null;
  total: number | null;
  status: StorageForecastStatus;
  days_left: number | null;
  per_day: number | null;       // octets par jour, peut être négatif
  history_days: number;
}

export interface StorageCapacity { min_days: number; storages: StorageForecast[] }

export interface MemoryNode { node: string; online: boolean; witness: boolean; total: number | null; used: number | null }

export type MemoryFailureStatus = "ok" | "short" | "no_survivor" | "unknown";

export interface MemoryFailure {
  node: string;
  status: MemoryFailureStatus;
  guests: number;
  needed: number | null;
  free: number | null;
  remaining: number | null;
  remaining_allocated: number | null;
  unplaced: { vmid: number; name: string | null }[];
}

export interface MemoryCapacity { nodes: MemoryNode[]; failures: MemoryFailure[] }
