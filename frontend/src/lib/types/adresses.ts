/** Adresses de secours d'une connexion (`GET /api/connections/{id}/addresses`). */
export type AddressProblem = "unreachable" | "certificate" | null;
export type Spare = { id: number; host: string; port: number; node: string; fingerprint: string; current: boolean; problem: AddressProblem };
export type Addresses = { max: number; primary: { host: string; port: number; current: boolean; problem: AddressProblem }; addresses: Spare[] };
export type AddressCheck = { reachable: boolean; node: string | null; fingerprint?: string; not_after?: string };
export type AddressSuggestion = { node: string; host: string; port: number };
