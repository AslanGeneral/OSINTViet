export interface Article {
  id: string;
  title: string;
  source: string;
  url: string;
  thumbnail: string;
  chapeau: string;
  content: string;
  relevance_score?: number;
  domain_tag?: string;
  ingested_at?: string;
}

export interface HouseholdImpact {
  category: string;
  expected_change_pct: number;
  layman_explanation: string;
}

export interface MacroBreakdownResponse {
  article_title: string;
  original_macro_thesis: string;
  layman_summary: string;
  micro_impacts: HouseholdImpact[];
  recommended_actions: string[];
  confidence_score: number;
}

export type DataSource = 'live' | 'cache' | 'unavailable';

export interface StockIndex {
  symbol: string;
  name: string;
  value: number;
  change: number | null;
  pct_change: number | null;
  high: number | null;
  low: number | null;
  trend: 'up' | 'down' | 'flat';
}

export interface EconomicIndicator {
  name: string;
  code: string;
  value: number;
  unit: string;
  previous: number | null;
  frequency: string;
  date: string;
  trend: 'up' | 'down' | 'flat';
}

export interface ParametersData {
  country_key: string;
  country_name: string;
  currency: string;
  stocks: StockIndex[];
  indicators: EconomicIndicator[];
  source: string;
  orchestrated: boolean;
  engine: string;
  data_source: DataSource;
  error?: string;
  last_updated: string;
  fetched_at?: string;
}

export interface HouseholdProfile {
  monthly_income_million_vnd?: number;
  monthly_expenditure_million_vnd?: number;
  budget_shares_w0?: [number, number, number, number]; // [food, energy, tuition/edu, other]
  n_adults?: number;
  n_children?: number;
  liquid_assets_million_vnd?: number;
  illiquid_assets_million_vnd?: number;
  debt_balance_million_vnd?: number;
  monthly_debt_service_million_vnd?: number;
  fx_assets_million_vnd?: number;
  fx_liabilities_million_vnd?: number;
  crra_rho?: number;
  equity_risk_premium?: number;
  return_variance?: number;
  psi_perm_pass?: number;
  phi_trans_pass?: number;
  beta_perm_macro?: number[];
  beta_trans_macro?: number[];
  equiv_method?: 'oecd_modified' | 'oecd_sqrt' | 'bls_ses';
  poverty_line_z_monthly_million_vnd?: number;
  notes?: string;
}

export interface PersonalContext {
  free_text?: string;
  region?: string;
  occupation_sector?: string;
  household_notes?: string;
  assets_liabilities_notes?: string;
  persist_opt_in?: boolean;
}

export type PipelineMode = 'macro' | 'micro' | 'dual' | 'auto';

export interface PipelineRunRequest {
  query: string;
  mode: PipelineMode;
  personal_context?: PersonalContext;
  household_profile?: HouseholdProfile;
  allow_dual?: boolean;
  dry_run?: boolean;
  use_live?: boolean;
  enable_orchestrator?: boolean;
  model?: string;
}

export type EffectiveMode = 'macro' | 'micro' | 'dual';
export type PipelineStatus = 'ok' | 'ok_with_warnings' | 'failed';
export type MagnitudeStatus = 'computed' | 'sourced' | 'not_estimated';

export interface MacroClaim {
  text: string;
  support: string[];
  [key: string]: unknown;
}

export interface MacroResult {
  run_id: string;
  summary: string;
  claims: MacroClaim[];
  warnings: string[];
  [key: string]: unknown;
}

export interface MicroTransmissionChain {
  channel: string;
  direction: 'positive' | 'negative' | 'ambiguous' | 'none';
  mechanism: string;
  magnitude_status: MagnitudeStatus;
  magnitude_value?: string | null;
  source_or_formula?: string | null;
  [key: string]: unknown;
}

export interface MicroResult {
  run_id: string;
  upstream_macro_used: boolean;
  transmission_chains: MicroTransmissionChain[];
  assumptions: string[];
  what_would_change_this: string[];
  warnings: string[];
  [key: string]: unknown;
}

export interface RevalidationCheck {
  name: 'grounding' | 'consistency' | 'completeness' | 'mode_integrity';
  passed: boolean;
  failed_items: string[];
  method: string;
  [key: string]: unknown;
}

export interface PurgeReport {
  attempted: boolean;
  committed: boolean;
  entries_removed: number;
  dry_run: boolean;
  outcome: string;
  audit_id?: string | null;
  [key: string]: unknown;
}

export interface RevalidationReport {
  run_id: string;
  passed: boolean;
  checks: RevalidationCheck[];
  purge?: PurgeReport | null;
  warnings: string[];
  [key: string]: unknown;
}

export interface StructuredError {
  error: true;
  code: string;
  message: string;
  suggestion: string;
  [key: string]: unknown;
}

export interface ClassifierResult {
  run_id: string;
  label: 'macro' | 'micro' | 'mixed';
  topic_tags: string[];
  confidence: number;
  rationale: string;
  routing_recommendation?: EffectiveMode | null;
  [key: string]: unknown;
}

export interface PipelineOutput {
  run_id: string;
  mode_used: EffectiveMode;
  status: PipelineStatus;
  macro?: MacroResult | null;
  micro?: MicroResult | null;
  validation?: RevalidationReport | null;
  warnings: string[];
  error?: StructuredError | null;
  classifier?: ClassifierResult | null;
  orchestration?: Record<string, unknown> | null;
  artifacts: Record<string, string>;
  started_at: string;
  finished_at?: string | null;
}

export interface SiteConfig {
  site_title: string;
  project_name: string;
  tagline: string;
  project_description: string;
  project_description_en: string;
  announcement: string;
  announcement_en?: string;
  auto_fetch_interval_hours: number;
  enable_live_scraper: boolean;
  enable_dual_mode: boolean;
  enable_dark_mode: boolean;
  show_ticker: boolean;
  custom_notice?: string;
}

export interface SystemStats {
  database: {
    articles_count: number;
    workflow_runs_count: number;
    cache_audits_count: number;
    status: string;
  };
  tokens: {
    gemini: string;
    cloud_openai: string;
    cohere: string;
    admin_passcode: string;
    unified_api?: string;
    unified_enabled?: boolean;
    unified_provider?: string;
  };
  llm_engine: {
    provider: string;
    local_ollama_url: string;
    local_model: string;
    cloud_model: string;
  };
  embedding: Record<string, any>;
  site_config: SiteConfig;
  timestamp: string;
}
