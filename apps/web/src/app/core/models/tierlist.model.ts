export const REGION_OPTIONS = ['na', 'lan', 'las'] as const;
export const TIER_OPTIONS = [
  'iron',
  'bronze',
  'silver',
  'gold',
  'platinum',
  'emerald',
  'diamond',
  'master',
] as const;
export const WINDOW_OPTIONS = ['current', '7d', '14d'] as const;
export const LANE_OPTIONS = ['top', 'jungle', 'middle', 'bottom', 'support'] as const;

export type Region = (typeof REGION_OPTIONS)[number];
export type Tier = (typeof TIER_OPTIONS)[number];
export type WindowKey = (typeof WINDOW_OPTIONS)[number];
export type Lane = (typeof LANE_OPTIONS)[number];

export const LEGACY_TIER_ALIASES: Readonly<Partial<Record<string, Tier>>> = {
  gold_plus: 'gold',
  platinum_plus: 'platinum',
  emerald_plus: 'emerald',
  diamond_plus: 'diamond',
  d2_plus: 'diamond',
  master_plus: 'master',
};

export function normalizeTier(value: string | null, fallback: Tier): Tier {
  if (value && (TIER_OPTIONS as readonly string[]).includes(value)) {
    return value as Tier;
  }

  if (value && Object.hasOwn(LEGACY_TIER_ALIASES, value)) {
    return LEGACY_TIER_ALIASES[value] ?? fallback;
  }

  return fallback;
}

export type SortOption = 'tier' | 'win_rate' | 'pick_rate' | 'difficulty' | 'ban_priority';
export type DifficultyTag = 'easy' | 'medium' | 'hard' | null;
export type DifficultyFilter = DifficultyTag | 'all';

export interface DifficultyObservation {
  batch: string;
  date: string;
  source: 'fresh' | 'transition' | 'mixed';
}

export interface SoloInput {
  acquired_at_utc: string;
  source: 'fresh' | 'transition';
}

export interface SoloLaneState {
  state: 'fresh' | 'historical' | 'insufficient_data' | 'unavailable';
  reason: string | null;
  evidence: {
    acquired_at_utc: string;
    ranked_season: number;
    difficulty_observation?: DifficultyObservation;
    warnings: string[];
  } | null;
}

export type TeamplayAvailability =
  | { state: 'available'; reason: null }
  | { state: 'insufficient_data'; reason: 'insufficient_professional_evidence' }
  | { state: 'unavailable'; reason: 'oracle_unavailable' | 'teamplay_generation_failed' };

export interface TierlistMeta {
  mode?: 'solo' | 'teamplay';
  availability?: TeamplayAvailability;
  oracle_season?: number;
  empty_lanes?: Partial<Record<Lane, 'solo_unavailable' | 'no_eligible_pro'>>;
  difficulty_observation?: DifficultyObservation;
  solo_inputs?: Partial<Record<Lane, SoloInput>>;
  professional_sample?: {
    last_match_at: string;
    leagues: string[];
    incomplete_records: boolean;
  };
  ranked_season?: number;
  lane_states?: Record<Lane, SoloLaneState>;
  source?: string;
  region: Region;
  tier: Tier;
  window: WindowKey;
  min_pick_rate?: number;
  allowed_tiers?: string[];
  generated_at_utc: string;
  is_partial: boolean;
  failed_lanes: Lane[];
  warnings: string[];
  difficulty_method?: string;
  difficulty_history_retention_days?: number;
  difficulty_history_min_samples?: number;
  difficulty_history_half_life_days?: number;
  difficulty_history_outlier_method?: string;
  difficulty_history_smoothed_count?: number;
  difficulty_history_fallback_count?: number;
  rank_mode?: string;
  difficulty_colors?: Record<string, string>;
  leagues_used?: string[];
  patches_used?: string[];
  total_games_filtered?: number;
  oracle_source?: string;
  oracle_downloaded_at?: string | null;
  oracle_selected_at?: string;
  oracle_last_match_at?: string | null;
  oracle_download_age_seconds?: number | null;
  oracle_data_age_seconds?: number | null;
  oracle_content_changed?: boolean | null;
  inclusion_mode?: string;
  excluded_zero_pro_count?: number;
  excluded_low_evidence_count?: number;
  score_formula?: string;
  pro_score_formula?: string;
  ban_credit_mode?: string;
  teamplay_ban_score_method?: string;
  teamplay_ban_score_formula?: string;
  eligibility_rule?: string;
}

export interface Champion {
  lane: Lane;
  rank: number | null;
  filtered_rank?: number;
  teamplay_rank?: number;
  teamplay_ban_score?: number | null;
  teamplay_ban_rank?: number | null;
  name: string;
  icon_url: string | null;
  champion_url: string | null;
  tier: string;
  win_rate: number | null;
  win_delta: number | null;
  pick_rate: number | null;
  ban_rate: number | null;
  pbi: number | null;
  delta: number | null;
  best_win_est?: number | null;
  mastery_gap_raw?: number | null;
  mastery_gap_pct?: number | null;
  difficulty_score?: number | null;
  difficulty_history_samples?: number;
  difficulty_history_applied?: boolean;
  difficulty?: DifficultyTag;
  difficulty_color?: string | null;
  difficulty_order?: number | null;
  solo_strength_score?: number | null;
  pro_pick_count?: number;
  pro_role_pick_rate?: number | null;
  pro_ban_count?: number;
  pro_ban_rate?: number | null;
  champion_total_role_picks?: number;
  role_pick_share?: number | null;
  role_adjusted_ban_rate?: number | null;
  pro_win_rate?: number | null;
  pro_score?: number | null;
  flex_clash_score?: number | null;
  pro_flex_roles?: number;
  badges?: string[];
}

export interface TeamplayOrigin {
  team: TierlistDataset;
  solo: TierlistDataset;
  origin: { teamplay_sha256: string; solo_sha256: string; basis_sha256: string };
}

export interface TeamplayRecovery {
  version: 1;
  sources: TeamplayOrigin[];
  display: Partial<Record<Lane, number>>;
  basis: Record<Lane, { picks: number; bans: number }> | null;
}

export interface TierlistDataset {
  recovery?: TeamplayRecovery;
  meta: TierlistMeta;
  data: Partial<Record<Lane, Champion[]>>;
}

export interface DataManifest {
  meta: {
    source: string;
    generated_at_utc: string;
  };
  supported: {
    regions: Region[];
    tiers: Tier[];
    windows: WindowKey[];
    lanes: Lane[];
  };
  datasets: Array<{
    mode: 'solo' | 'teamplay';
    availability?: TeamplayAvailability;
    sha256?: string;
    recovery?: { version: 1; served_count: number; historical_lanes: Lane[] };
    region: Region;
    tier: Tier;
    window: WindowKey;
    path: string;
    status: string;
    generated_at_utc: string | null;
    is_partial: boolean;
    failed_lanes: Lane[];
    warnings: string[];
    champion_count: number;
    error?: string;
  }>;
}
