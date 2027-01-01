import { BreakpointObserver } from '@angular/cdk/layout';
import { CommonModule, ViewportScroller } from '@angular/common';
import { Component, DestroyRef, OnInit, inject, ChangeDetectionStrategy, afterNextRender, ElementRef, Injector } from '@angular/core';
import { takeUntilDestroyed } from '@angular/core/rxjs-interop';
import { ActivatedRoute, NavigationStart, Router, RouterLink, Scroll } from '@angular/router';
import { MatButtonModule } from '@angular/material/button';
import { MatSelectModule } from '@angular/material/select';
import { MatProgressSpinnerModule } from '@angular/material/progress-spinner';
import { MatSidenavModule } from '@angular/material/sidenav';
import { Subscription } from 'rxjs';
import { HttpErrorResponse } from '@angular/common/http';

import { ChampionCardComponent } from '../../components/champion-card/champion-card.component';
import { EasyClashLineupComponent } from '../../components/easy-clash-lineup/easy-clash-lineup.component';
import { FilterBarComponent } from '../../components/filter-bar/filter-bar.component';
import { LaneTabsComponent } from '../../components/lane-tabs/lane-tabs.component';
import { RankedIconComponent } from '../../components/ranked-icon/ranked-icon.component';
import { RecommendedBansComponent } from '../../components/recommended-bans/recommended-bans.component';
import {
  DEFAULT_RESULTS_QUERY,
  LANE_LABELS,
  ProductMode,
  REGION_SHORT_LABELS,
  ResultsQuery,
  TIER_LABELS,
  WINDOW_LABELS,
} from '../../core/models/selection.model';
import {
  Champion,
  DifficultyFilter,
  LANE_OPTIONS,
  Lane,
  LEGACY_TIER_ALIASES,
  Region,
  SortOption,
  Tier,
  TierlistDataset,
  WindowKey,
} from '../../core/models/tierlist.model';
import { readResultsQuery } from '../../core/models/results-query';
import { exactUtc, roleEvidence, RoleEvidence, validDifficulty } from '../../core/utils/role-evidence';
import { presentation } from '../../core/utils/teamplay-recovery';
import { TierlistService } from '../../core/services/tierlist.service';
import {
  buildEasyClashLineup,
  EasyClashLineupResult,
} from '../../core/utils/easy-clash-lineup';

@Component({
  selector: 'app-results-page',
  imports: [
    CommonModule,
    RouterLink,
    MatButtonModule,
    MatSelectModule,
    RankedIconComponent,
    MatProgressSpinnerModule,
    MatSidenavModule,
    LaneTabsComponent,
    FilterBarComponent,
    ChampionCardComponent,
    EasyClashLineupComponent,
    RecommendedBansComponent,
  ],
  templateUrl: './results-page.component.html',
  changeDetection: ChangeDetectionStrategy.Eager,
  styleUrl: './results-page.component.css',
})
export class ResultsPageComponent implements OnInit {
  readonly laneOrder: Lane[] = [...LANE_OPTIONS];
  readonly laneLabels = LANE_LABELS;
  readonly regionLabels = REGION_SHORT_LABELS;
  readonly sortOptions: Record<SortOption, string> = {
    tier: 'Pick ranking', win_rate: 'Win rate', pick_rate: 'Pick rate', difficulty: 'Difficulty', ban_priority: 'Ban priority',
  };
  readonly sortKeys = Object.keys(this.sortOptions) as SortOption[];
  readonly difficultyOptions = ['all', 'easy', 'medium', 'hard'] as const;
  readonly tierLabels = TIER_LABELS;
  readonly windowLabels = WINDOW_LABELS;

  private readonly destroyRef = inject(DestroyRef);
  private readonly breakpointObserver = inject(BreakpointObserver);
  private readonly injector = inject(Injector);
  private readonly viewportScroller = inject(ViewportScroller);
  private historyNavigationId: number | null = null;
  private historyPosition: [number, number] | null = null;
  private datasetRendered = false;

  readonly exactUtc = exactUtc;
  evidence?: RoleEvidence;
  private auxiliary?: TierlistDataset;
  private auxiliaryRequest?: Subscription;
  invalidResponse = false;
  competitiveMessage = '';
  requestState: 'competitive' | 'loading' | 'success' | 'unavailable' | 'failure' = 'loading';
  showSpinner = false;
  private request?: Subscription;
  private requestId = 0;
  private retryFocusPending = false;
  private readonly cancelRetryFocus = () => { this.retryFocusPending = false; };
  private spinnerTimer?: ReturnType<typeof setTimeout>;
  get isLoading(): boolean { return this.requestState === 'loading'; }
  filtersOpen = false;
  private filterFocusSequence = 0;
  private filterTrigger?: HTMLElement;
  availableLanes: Lane[] = [...LANE_OPTIONS];
  laneCounts: Partial<Record<Lane, number>> = {};
  champions: Champion[] = [];
  spotlightChampion: Champion | null = null;
  spotlightRank: number | null = null;
  recommendedBans: Champion[] = [];
  easyClashLineup: EasyClashLineupResult | null = null;
  easyClashLineupExpanded = false;
  get difficultyFilter(): DifficultyFilter { return this.query.difficulty; }

  query: ResultsQuery = { ...DEFAULT_RESULTS_QUERY };

  private dataset: TierlistDataset | null = null;
  private datasetKey = '';
  private banPriorities = new Map<string, number>();

  constructor(
    private readonly route: ActivatedRoute,
    private readonly router: Router,
    private readonly tierlistService: TierlistService,
    private readonly element: ElementRef<HTMLElement>,
  ) {
    const navigation = this.router.currentNavigation();
    const trigger = navigation?.trigger;
    this.historyNavigationId = trigger === 'popstate' ? navigation!.id : null;
    this.router.events.pipe(takeUntilDestroyed(this.destroyRef)).subscribe((event) => {
      if (event instanceof NavigationStart) {
        this.historyNavigationId = event.navigationTrigger === 'popstate' ? event.id : null;
        this.historyPosition = null;
      } else if (event instanceof Scroll && event.routerEvent.id === this.historyNavigationId && event.position) {
        this.historyPosition = event.position;
        this.restoreHistoryPosition();
      }
    });
    afterNextRender(() => {
      if (trigger !== 'popstate') {
        this.element.nativeElement.querySelector<HTMLElement>('h1')?.focus({ preventScroll: true });
      }
    });
  }

  ngOnInit(): void {
    this.destroyRef.onDestroy(() => {
      this.requestId++;
      this.request?.unsubscribe();
      this.auxiliaryRequest?.unsubscribe();
      clearTimeout(this.spinnerTimer);
      this.stopRetryFocusTracking();
    });
    this.breakpointObserver.observe('(max-width: 1080px)')
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe(({ matches }) => {
        if (!matches && this.filtersOpen) this.closeFilters();
      });

    this.route.queryParamMap
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe((params) => {
        const rawTier = params.get('tier');
        this.query = readResultsQuery(params);
        const { mode, region, tier, window } = this.query;

        if (rawTier && Object.hasOwn(LEGACY_TIER_ALIASES, rawTier)) {
          void this.router.navigate([], {
            relativeTo: this.route,
            queryParams: { tier },
            queryParamsHandling: 'merge',
            replaceUrl: true,
            scroll: 'manual',
          });
        }

        const nextKey = `${mode}:${region}:${tier}:${window}`;
        if (nextKey !== this.datasetKey) {
          this.loadDataset(nextKey);
          return;
        }

        this.refreshView();
      });
  }

  onLaneChange(lane: Lane): void {
    this.updateQuery({ lane });
  }

  onSortChange(sort: SortOption): void {
    this.updateQuery({ sort });
  }

  onDifficultyChange(filter: DifficultyFilter): void {
    if (filter !== null) {
      this.updateQuery({ difficulty: filter });
    }
  }

  clearDifficulty(): void {
    this.onDifficultyChange('all');
    afterNextRender(() => this.element.nativeElement.querySelector<HTMLElement>('#picks-heading')?.focus({ preventScroll: true }), { injector: this.injector });
  }

  async viewSolo(): Promise<void> {
    const changed = await this.router.navigate([], {
      relativeTo: this.route,
      queryParams: { ...this.query, mode: 'solo' },
      scroll: 'manual',
    });
    if (changed && !this.destroyRef.destroyed && this.query.mode === 'solo') {
      this.element.nativeElement.querySelector<HTMLElement>('h1')?.focus();
    }
  }

  onModeChange(mode: ProductMode): void {
    this.updateQuery({ mode, sort: DEFAULT_RESULTS_QUERY.sort });
  }

  onRegionChange(region: Region): void {
    this.updateQuery({ region });
  }

  onTierChange(tier: Tier): void {
    this.updateQuery({ tier });
  }

  onWindowChange(window: WindowKey): void {
    this.updateQuery({ window });
  }

  openFilters(trigger?: HTMLElement): void {
    this.filterTrigger = trigger;
    this.filtersOpen = true;
    const sequence = ++this.filterFocusSequence;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      afterNextRender(() => this.focusFiltersWhenVisible(sequence), { injector: this.injector });
    }
  }

  closeFilters(): void {
    this.filtersOpen = false;
    this.filterFocusSequence++;
  }

  focusFilters(): void {
    if (!this.filtersOpen) return;
    const heading = this.element.nativeElement.querySelector<HTMLElement>('.results-shell__drawer h2');
    heading?.scrollIntoView({ block: 'center' });
    heading?.focus({ preventScroll: true });
  }

  private focusFiltersWhenVisible(sequence: number): void {
    if (this.destroyRef.destroyed || !this.filtersOpen || sequence !== this.filterFocusSequence) return;
    const heading = this.element.nativeElement.querySelector<HTMLElement>('.results-shell__drawer h2');
    // Material can emit opened before the reduced-motion drawer is focusable.
    if (heading && getComputedStyle(heading).visibility === 'visible') {
      this.focusFilters();
    } else {
      requestAnimationFrame(() => this.focusFiltersWhenVisible(sequence));
    }
  }

  onFiltersClosedStart(): void {
    this.filtersOpen = false;
    this.filterFocusSequence++;
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) this.restoreFilterFocus();
  }

  restoreFilterFocus(): void {
    if (this.filtersOpen) return;
    const target = this.filterTrigger?.isConnected ? this.filterTrigger
      : this.element.nativeElement.querySelector<HTMLElement>('.filters-trigger')
      ?? this.element.nativeElement.querySelector<HTMLElement>('h1');
    target?.focus();
  }

  trackByChampion(_index: number, champion: Champion): string {
    return this.query.lane + ':' + champion.name;
  }

  jumpToCanonical(): void {
    this.jumpToTask('canonical-pick', 'center');
  }

  jumpToTask(id: string, block: ScrollLogicalPosition = 'start'): void {
    const heading = this.element.nativeElement.querySelector<HTMLElement>(`#${id}`);
    heading?.scrollIntoView({ block });
    heading?.focus({ preventScroll: true });
  }

  banPriorityFor(champion: Champion): number | null {
    return this.banPriorities.get(champion.name) ?? null;
  }

  get origin() { return this.evidence?.origin; }
  get datasetMeta() { return this.evidence?.meta; }
  get teamReason() { return this.evidence?.teamReason; }
  get laneState() { return this.evidence?.laneState; }
  get historicalDate() { return this.evidence?.historicalDate ?? ''; }
  get recoveryNote() { return this.evidence?.recoveryNote ?? ''; }

  onEvidenceToggle(details: HTMLDetailsElement): void {
    if (details.open) this.loadSoloEvidence();
  }

  private loadSoloEvidence(): void {
    if (!this.evidence?.needsSolo || this.auxiliaryRequest) return;
    const { region, tier, window } = this.query;
    const requestId = this.requestId;
    this.auxiliaryRequest = this.tierlistService.getDataset(region, tier, window)
      .pipe(takeUntilDestroyed(this.destroyRef))
      .subscribe({
        next: (solo) => {
          if (requestId !== this.requestId || !this.dataset) return;
          this.auxiliary = solo;
          this.evidence = roleEvidence(this.dataset, this.query.lane, this.query.mode, solo);
        },
        // The verified ranking remains usable without supplementary dates.
        error: () => {},
      });
  }

  get hasTeamPicks(): boolean {
    return !!this.dataset?.data[this.query.lane]?.length;
  }

  get lineupCoverage(): 'missing' | 'mixed' | 'coherent' {
    const dataset = this.dataset;
    if (!dataset || this.laneOrder.some(lane => !dataset.data[lane]?.length)) return 'missing';

    // Only populated roles contribute an origin. Index zero is a valid historical batch.
    const origins = this.laneOrder.map(lane => dataset.recovery?.display[lane] ?? 'current');
    return new Set(origins).size === 1 ? 'coherent' : 'mixed';
  }

  get warnings(): string[] { return this.datasetMeta?.warnings ?? []; }
  get failedLanes(): Lane[] { return this.datasetMeta?.failed_lanes ?? []; }
  get missingLanes(): Lane[] { return this.dataset ? this.laneOrder.filter(lane => !Array.isArray(this.dataset?.data[lane])) : []; }
  get hasDatasetWarning(): boolean {
    if (this.teamReason || this.evidence?.transition || this.evidence?.limited) return true;
    if (this.laneState) return this.laneState.state !== 'fresh';
    return Boolean(this.datasetMeta?.is_partial || this.failedLanes.length || this.missingLanes.length ||
      this.warnings.some((warning) => /only had .* patch|datacompleteness|source dataset is partial/i.test(warning)));
  }
  get qualityMessage(): string {
    if (this.origin) return 'Historical picks and bans from ' + this.historicalDate;
    if (this.teamReason) return this.recoveryNote;
    switch (this.laneState?.state) {
      case 'historical': return 'Historical picks and bans from ' + this.historicalDate;
      case 'insufficient_data': return 'Insufficient data';
      case 'unavailable': return 'Recommendations temporarily unavailable';
    }
    const notes: string[] = [];
    if (this.failedLanes.length || this.warnings.some(w => /solo source dataset is partial/i.test(w))) notes.push('Ladder coverage is limited.');
    if (this.missingLanes.length) notes.push('Some lanes are unavailable.');
    if (this.evidence?.limited) notes.push('Professional coverage is limited.');
    if (!notes.length && this.datasetMeta?.is_partial) notes.push('Some underlying data is partial.');
    return notes.join(' ');
  }
  get laneAvailability(): 'eligible' | 'filtered' | 'empty' | 'unavailable' {
    const lane = this.dataset?.data[this.query.lane];
    if (this.laneState?.state === 'insufficient_data' || this.laneState?.state === 'unavailable') return 'unavailable';
    if (!Array.isArray(lane) || (this.failedLanes.includes(this.query.lane) && !lane.length)) return 'unavailable';
    if (!lane.length) return 'empty';
    return this.champions.length ? 'eligible' : 'filtered';
  }
  get statusText(): string {
    switch (this.requestState) {
      case 'competitive': return this.competitiveMessage + ' Solo Queue remains available.';
      case 'loading': return 'Loading recommendations';
      case 'unavailable': return 'Dataset unavailable';
      case 'failure': return 'Request failed';
      case 'success': {
        if (this.teamReason && !this.origin) return this.laneLabels[this.query.lane] + '. ' + this.qualityMessage;
        if (this.origin || this.laneState && this.laneState.state !== 'fresh') {
          const filtered = this.laneAvailability === 'filtered' ? ' No matching picks.' : '';
          return `${this.laneLabels[this.query.lane]}. ${this.qualityMessage}. ${this.recoveryNote}${filtered}`;
        }
        if (this.laneAvailability === 'unavailable') return 'Selected lane unavailable';
        if (this.laneAvailability === 'empty') return 'No picks available in selected lane';
        if (this.laneAvailability === 'filtered') {
          return this.failedLanes.includes(this.query.lane)
            ? 'No matching picks. Selected lane has partial results.'
            : 'No matching picks';
        }
        const context = this.evidence?.ranked ? this.laneLabels[this.query.lane] + '. ' : '';
        const count = `${context}${this.champions.length} ${this.champions.length === 1 ? 'pick' : 'picks'} available`;
        if (this.evidence?.windowNote) return count + '. ' + this.evidence.windowNote;
        return this.hasDatasetWarning
          ? `${count}. Limited data coverage.`
          : this.warnings.length || this.datasetMeta?.is_partial === undefined
            ? `${count}. Review data details.`
            : count;
      }
    }
  }
  retry(event: Event): void {
    const ownedFocus = document.activeElement === event.currentTarget;
    this.loadDataset(this.datasetKey, ownedFocus);
  }

  private loadDataset(nextKey: string, retryFocus = false): void {
    this.request?.unsubscribe();
    this.stopRetryFocusTracking();
    this.retryFocusPending = retryFocus;
    if (retryFocus) {
      document.addEventListener('pointerdown', this.cancelRetryFocus, true);
      document.addEventListener('keydown', this.cancelRetryFocus, true);
      document.addEventListener('focusin', this.cancelRetryFocus, true);
    }
    clearTimeout(this.spinnerTimer);
    const requestId = ++this.requestId;
    this.datasetRendered = false;
    this.datasetKey = nextKey;
    this.dataset = null;
    this.evidence = undefined;
    this.auxiliaryRequest?.unsubscribe();
    this.auxiliaryRequest = undefined;
    this.auxiliary = undefined;
    this.invalidResponse = false;
    this.competitiveMessage = '';
    this.champions = [];
    this.spotlightChampion = null;
    this.spotlightRank = null;
    this.recommendedBans = [];
    this.easyClashLineup = null;
    this.easyClashLineupExpanded = false;
    this.banPriorities.clear();
    this.laneCounts = {};
    this.availableLanes = [...this.laneOrder];
    this.requestState = 'loading';
    this.showSpinner = false;
    this.spinnerTimer = setTimeout(() => { if (requestId === this.requestId) this.showSpinner = true; }, 200);
    const historyNavigationId = this.historyNavigationId;
    const dataset$ = this.query.mode === 'teamplay'
      ? this.tierlistService.getTeamplayDataset(this.query.region, this.query.tier, this.query.window)
      : this.tierlistService.getDataset(this.query.region, this.query.tier, this.query.window);
    this.request = dataset$.pipe(takeUntilDestroyed(this.destroyRef)).subscribe({
      next: (dataset) => {
        if (requestId !== this.requestId) return;
        if (!this.isValidDataset(dataset)) {
          this.invalidResponse = true;
          this.finishWithoutRanking('failure');
          return;
        }
        clearTimeout(this.spinnerTimer);
        const availability = dataset.meta.availability;
        if (availability && availability.state !== 'available' && !Object.keys(dataset.recovery?.display ?? {}).length) {
          this.evidence = roleEvidence(dataset, this.query.lane, this.query.mode);
          this.competitiveMessage = availability.state === 'insufficient_data'
            ? 'There isn’t enough competitive data for recommendations yet.'
            : availability.reason === 'teamplay_generation_failed'
              ? 'Flex / Clash picks are temporarily unavailable.'
              : 'Competitive data is temporarily unavailable.';
          this.finishWithoutRanking('competitive');
          return;
        }
        // Resolve once, before filters, counts, ranking, bans and lineup.
        this.dataset = presentation(dataset);
        this.easyClashLineup = this.query.mode === 'teamplay' && this.lineupCoverage === 'coherent'
          ? buildEasyClashLineup(this.dataset) : null;
        this.availableLanes = dataset.meta.lane_states || availability ? [...this.laneOrder] : this.laneOrder.filter(lane => Array.isArray(dataset.data[lane]) && (dataset.data[lane]!.length > 0 || !this.failedLanes.includes(lane)));
        this.laneCounts = this.laneOrder.reduce<Partial<Record<Lane, number>>>((counts, lane) => {
          const rows = this.dataset?.data[lane];
          if (rows) counts[lane] = rows.length;
          return counts;
        }, {});
        this.requestState = 'success';
        this.refreshView();
        afterNextRender(() => {
          if (requestId !== this.requestId) return;
          if (this.retryFocusPending && (document.activeElement === document.body || !document.activeElement?.isConnected)) {
            this.element.nativeElement.querySelector<HTMLElement>('#picks-heading')?.focus({ preventScroll: true });
          }
          this.stopRetryFocusTracking();
          if (historyNavigationId !== null && this.historyNavigationId === historyNavigationId) {
            this.datasetRendered = true;
            this.restoreHistoryPosition();
          }
        }, { injector: this.injector });
      },
      error: (error: unknown) => {
        if (requestId !== this.requestId) return;
        this.invalidResponse = !(error instanceof HttpErrorResponse) || error.status === 200;
        this.finishWithoutRanking(error instanceof HttpErrorResponse && (error.status === 404 || error.status === 410) ? 'unavailable' : 'failure');
      },
    });
  }

  private isValidDataset(dataset: TierlistDataset): boolean {
    if (!dataset || typeof dataset !== 'object' || !dataset.data || typeof dataset.data !== 'object' || Array.isArray(dataset.data) || !dataset.meta || typeof dataset.meta !== 'object' || Array.isArray(dataset.meta)) return false;
    const meta = dataset.meta;
    if (dataset.recovery !== undefined && (this.query.mode !== 'teamplay' || !meta.availability)) return false;
    if (meta.generated_at_utc && (typeof meta.generated_at_utc !== 'string' || !Number.isFinite(Date.parse(meta.generated_at_utc)))) return false;
    if (meta.warnings != null && (!Array.isArray(meta.warnings) || meta.warnings.some(w => typeof w !== 'string'))) return false;
    if (meta.failed_lanes != null && (!Array.isArray(meta.failed_lanes) || meta.failed_lanes.some(lane => !this.laneOrder.includes(lane)))) return false;
    for (const values of [meta.leagues_used, meta.patches_used]) {
      if (values != null && (!Array.isArray(values) || values.some(value => typeof value !== 'string'))) return false;
    }
    for (const stamp of [meta.oracle_downloaded_at, meta.oracle_selected_at, meta.oracle_last_match_at]) {
      if (stamp != null && (typeof stamp !== 'string' || !Number.isFinite(Date.parse(stamp)))) return false;
    }
    if (meta.mode && meta.mode !== this.query.mode) return false;
    if (this.query.mode === 'solo' && (meta.professional_sample || meta.solo_inputs)) return false;
    if (meta.difficulty_observation && (meta.region !== this.query.region || meta.tier !== this.query.tier ||
        meta.window !== this.query.window || !meta.difficulty_observation.batch ||
        !['fresh', 'transition', 'mixed'].includes(meta.difficulty_observation.source))) return false;
    if (meta.availability !== undefined) {
      const value = meta.availability;
      if (this.query.mode !== 'teamplay' || meta.mode !== 'teamplay' || !value || Object.keys(value).length !== 2 || meta.lane_states !== undefined ||
          meta.region !== this.query.region || meta.tier !== this.query.tier || meta.window !== this.query.window ||
          !Number.isInteger(meta.ranked_season) || !Number.isInteger(meta.oracle_season) || !meta.generated_at_utc ||
          Object.keys(dataset.data).length !== this.laneOrder.length ||
          !this.laneOrder.every(lane => Array.isArray(dataset.data[lane]))) return false;
      const hasPicks = this.laneOrder.some(lane => dataset.data[lane]!.length > 0);
      if (value.state === 'available') {
        if (value.reason !== null || !hasPicks || meta.ranked_season !== meta.oracle_season) return false;
      } else {
        const validReason = value.state === 'insufficient_data'
          ? value.reason === 'insufficient_professional_evidence'
          : value.state === 'unavailable' &&
            (value.reason === 'oracle_unavailable' || value.reason === 'teamplay_generation_failed');
        return validReason && (value.reason === 'oracle_unavailable' || meta.ranked_season === meta.oracle_season) &&
          !hasPicks && meta.is_partial === false && meta.failed_lanes?.length === 0 &&
          meta.warnings?.length === 0 && !meta.rank_mode && !meta.score_formula && !meta.empty_lanes &&
          !meta.teamplay_ban_score_method && (value.reason !== 'oracle_unavailable' ||
            (!meta.patches_used && !meta.oracle_source && meta.total_games_filtered === undefined));
      }
    } else if (meta.oracle_season !== undefined) return false;
    if (meta.lane_states !== undefined) {
      if (this.query.mode !== 'solo' || !meta.lane_states || typeof meta.ranked_season !== 'number' ||
          !Number.isInteger(meta.ranked_season) ||
          meta.region !== this.query.region || meta.tier !== this.query.tier || meta.window !== this.query.window) return false;
      for (const lane of this.laneOrder) {
        const item = meta.lane_states[lane];
        const rows = dataset.data[lane];
        if (!item || !Array.isArray(rows)) return false;
        if (item.state === 'fresh' ? item.reason !== null : typeof item.reason !== 'string' || !item.reason) return false;
        const insufficient = item.reason === 'no_eligible' || item.reason === 'insufficient_source';
        if (item.state === 'historical' || item.state === 'fresh') {
          const evidence = item.evidence;
          if (!rows.length || !evidence || !Number.isInteger(evidence.ranked_season) ||
              evidence.ranked_season > meta.ranked_season || !Array.isArray(evidence.warnings) ||
              evidence.warnings.some(warning => typeof warning !== 'string') ||
              typeof evidence.acquired_at_utc !== 'string' || !/(Z|\+00:00)$/.test(evidence.acquired_at_utc) ||
              !(Date.parse(evidence.acquired_at_utc) <= Date.parse(meta.generated_at_utc)) ||
              (evidence.difficulty_observation && (
                !['fresh', 'transition'].includes(evidence.difficulty_observation.source) ||
                evidence.difficulty_observation.date !== evidence.acquired_at_utc.slice(0, 10) ||
                !evidence.difficulty_observation.batch || (item.state === 'fresh' &&
                  evidence.difficulty_observation.batch !== meta.difficulty_observation?.batch))) ||
              (item.state === 'fresh' && evidence.ranked_season !== meta.ranked_season)) return false;
        } else if (item.state !== (insufficient ? 'insufficient_data' : 'unavailable') || rows.length || item.evidence !== null) return false;
      }
    }
    return this.laneOrder.every(lane => {
      const champions = dataset.data[lane];
      return champions == null || (Array.isArray(champions) && champions.every(champion =>
        champion && typeof champion === 'object' && typeof champion.name === 'string' &&
        (!meta.difficulty_observation || (champion.lane === lane &&
          validDifficulty(champion, meta.difficulty_history_min_samples)))));
    });
  }

  private stopRetryFocusTracking(): void {
    document.removeEventListener('pointerdown', this.cancelRetryFocus, true);
    document.removeEventListener('keydown', this.cancelRetryFocus, true);
    document.removeEventListener('focusin', this.cancelRetryFocus, true);
    this.retryFocusPending = false;
  }

  private finishWithoutRanking(state: 'competitive' | 'unavailable' | 'failure'): void {
    clearTimeout(this.spinnerTimer);
    this.showSpinner = false;
    this.requestState = state;
    const requestId = this.requestId;
    const historyNavigationId = this.historyNavigationId;
    afterNextRender(() => {
      if (requestId !== this.requestId) return;
      if (this.retryFocusPending && (document.activeElement === document.body || !document.activeElement?.isConnected)) {
        const target = state === 'failure'
          ? this.element.nativeElement.querySelector<HTMLElement>('.recovery-state__action')
          : this.element.nativeElement.querySelector<HTMLElement>('.recovery-state[tabindex="-1"]');
        target?.focus({ preventScroll: true });
      }
      this.stopRetryFocusTracking();
    }, { injector: this.injector });
    if (historyNavigationId !== null) {
      afterNextRender(() => {
        if (requestId === this.requestId && historyNavigationId === this.historyNavigationId) {
          this.datasetRendered = true;
          this.restoreHistoryPosition();
        }
      }, { injector: this.injector });
    }
  }

  private refreshView(): void {
    if (!this.dataset) {
      return;
    }

    if (this.evidence?.lane !== this.query.lane) {
      this.easyClashLineupExpanded = false;
      this.evidence = roleEvidence(this.dataset, this.query.lane, this.query.mode, this.auxiliary);
      if (this.element.nativeElement.querySelector('.data-details[open]')) this.loadSoloEvidence();
    }
    const laneChampions = this.dataset.data[this.query.lane] ?? [];
    this.selectSpotlight(laneChampions);
    const rankedBans = this.query.mode === 'solo'
      ? laneChampions
          .filter((champion) => champion.pbi !== null && champion.pbi > 0)
          .sort((a, b) => this.compareBanPriority(a, b))
      : laneChampions
          .filter((champion) => (champion.teamplay_ban_rank ?? 0) > 0)
          .sort((a, b) => this.compareBanPriority(a, b));

    this.banPriorities = new Map(
      rankedBans.map((champion, index) => [
        champion.name, this.query.mode === 'teamplay' ? champion.teamplay_ban_rank! : index + 1,
      ]),
    );
    this.recommendedBans = rankedBans.slice(0, 3);

    let next = [...laneChampions];

    if (this.difficultyFilter !== 'all') {
      next = next.filter((champion) => champion.difficulty === this.difficultyFilter);
    }

    switch (this.query.sort) {
      case 'win_rate':
        next.sort((a, b) => (b.win_rate ?? -1) - (a.win_rate ?? -1));
        break;
      case 'pick_rate':
        next.sort((a, b) => (b.pick_rate ?? -1) - (a.pick_rate ?? -1));
        break;
      case 'difficulty':
        next.sort((a, b) => (a.difficulty_order ?? 999) - (b.difficulty_order ?? 999));
        break;
      case 'ban_priority':
        next.sort((a, b) => this.compareBanPriority(a, b));
        break;
      default:
        next.sort((a, b) => {
          const rankA = this.query.mode === 'teamplay'
            ? a.teamplay_rank ?? a.filtered_rank ?? a.rank ?? 999
            : a.filtered_rank ?? a.rank ?? 999;
          const rankB = this.query.mode === 'teamplay'
            ? b.teamplay_rank ?? b.filtered_rank ?? b.rank ?? 999
            : b.filtered_rank ?? b.rank ?? 999;

          return rankA - rankB;
        });
        break;
    }

    this.champions = next;
  }

  private restoreHistoryPosition(): void {
    if (this.datasetRendered && this.historyPosition) {
      this.viewportScroller.scrollToPosition(this.historyPosition);
      this.historyPosition = null;
      this.historyNavigationId = null;
    }
  }

  private selectSpotlight(laneChampions: Champion[]): void {
    let strongestChampion: Champion | null = null;
    let strongestRank: number | null = null;

    for (const champion of laneChampions) {
      if (this.difficultyFilter !== 'all' && champion.difficulty !== this.difficultyFilter) {
        continue;
      }

      const rank = this.canonicalRankFor(champion);
      if (rank === null) {
        continue;
      }

      if (
        strongestRank === null
        || rank < strongestRank
        || (rank === strongestRank && champion.name.localeCompare(strongestChampion?.name ?? '') < 0)
      ) {
        strongestChampion = champion;
        strongestRank = rank;
      }
    }

    this.spotlightChampion = strongestChampion;
    this.spotlightRank = strongestRank;
  }

  private canonicalRankFor(champion: Champion): number | null {
    const rank = this.query.mode === 'teamplay'
      ? champion.teamplay_rank ?? champion.filtered_rank ?? champion.rank
      : champion.filtered_rank ?? champion.rank;

    return typeof rank === 'number' && Number.isFinite(rank) && rank > 0 ? rank : null;
  }

  private compareBanPriority(a: Champion, b: Champion): number {
    if (this.query.mode === 'teamplay') {
      return (a.teamplay_ban_rank ?? Number.MAX_SAFE_INTEGER)
        - (b.teamplay_ban_rank ?? Number.MAX_SAFE_INTEGER)
        || a.name.localeCompare(b.name);
    }

    const positiveA = a.pbi !== null && a.pbi > 0;
    const positiveB = b.pbi !== null && b.pbi > 0;

    if (positiveA !== positiveB) {
      return positiveA ? -1 : 1;
    }

    if (positiveA && positiveB && a.pbi !== b.pbi) {
      return (b.pbi ?? 0) - (a.pbi ?? 0);
    }

    const rankA = a.filtered_rank ?? a.rank ?? Number.MAX_SAFE_INTEGER;
    const rankB = b.filtered_rank ?? b.rank ?? Number.MAX_SAFE_INTEGER;

    return rankA - rankB || a.name.localeCompare(b.name);
  }

  private updateQuery(update: Partial<ResultsQuery>): void {
    this.router.navigate([], {
      relativeTo: this.route,
      queryParams: update,
      queryParamsHandling: 'merge',
      scroll: 'manual',
    });
  }

}
