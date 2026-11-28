/**
 * Response/request shapes of the six backend services, transcribed from the generated OpenAPI
 * contracts in docs/openapi/*.json (the source of truth). Pure types: safe to import anywhere.
 */

export type Role = 'TENANT_ADMIN' | 'MEMBER';

// ---- User ---------------------------------------------------------------------------------------
export interface UserOut {
	id: string;
	email: string;
	display_name: string;
	role: Role;
	tenant_id: string;
	timezone: string;
	created_at: string;
}
export interface TenantDetail {
	id: string;
	name: string;
	slug: string;
	member_count: number;
	my_role: Role;
	created_at: string;
}
export interface TokenResponse {
	access_token: string;
	token_type?: string;
	expires_in: number;
}
export interface InviteOut {
	id: string;
	status: 'PENDING' | 'REDEEMED' | 'EXPIRED';
	created_at: string;
	created_by: string;
	expires_at: string;
	redeemed_by?: string | null;
}
export interface InviteCreated {
	id: string;
	token: string;
	share_path: string;
	expires_at: string;
}
export interface TenantMember {
	id: string;
	display_name: string;
	email: string;
	role: Role;
	status: 'ACTIVE' | 'INACTIVE';
	created_at: string;
}

// ---- Activity -----------------------------------------------------------------------------------
export type Frequency = 'DAILY' | 'WEEKLY_DAYS';
export type OccurrenceStatus = 'OPEN' | 'DONE' | 'MISSED';

export interface ScheduleIn {
	frequency: Frequency;
	timezone: string;
	weekdays?: number[] | null;
	window_start?: string;
	window_end?: string;
}
export interface ScheduleVersion {
	id: string;
	version_number: number;
	frequency: Frequency;
	weekdays: number[];
	timezone: string;
	window_start: string;
	window_end: string;
	effective_from: string;
	effective_from_utc: string;
	superseded: boolean;
	created_at: string;
	created_by_source?: 'USER' | 'RECOMMENDATION';
}
export interface Habit {
	id: string;
	name: string;
	description: string | null;
	unit: string;
	target_value: string;
	integration_metric: string | null;
	status: 'ACTIVE' | 'ARCHIVED';
	schedule: ScheduleVersion | null;
	pending_schedule: ScheduleVersion | null;
	created_at: string;
	updated_at: string;
	archived_at: string | null;
}
export interface Occurrence {
	id: string;
	habit_id: string;
	schedule_version_id: string;
	local_date: string;
	status: OccurrenceStatus;
	progress_value: string;
	target_value: string;
	window_start_utc: string;
	window_end_utc: string;
	closes_at: string;
	late_deadline: string;
	late: boolean;
	completed_at: string | null;
	missed_reason: string | null;
	state_version: number;
}
export interface ActivityLog {
	id: string;
	habit_id: string;
	occurrence_id: string;
	value: string;
	note: string | null;
	source: 'MANUAL' | 'INTEGRATION';
	event_time: string;
	ingested_at: string;
}
export interface LogResult {
	duplicate: boolean;
	transition: 'NONE' | 'COMPLETED' | 'CORRECTED';
	log: ActivityLog;
	occurrence: Occurrence;
}
export interface MissedResult {
	changed: boolean;
	occurrence: Occurrence;
}

// ---- Challenge ----------------------------------------------------------------------------------
export type Visibility = 'PUBLIC' | 'PRIVATE';
export type ChallengePhase = 'UPCOMING' | 'RUNNING' | 'ENDED' | 'CANCELLED';
export type ParticipationStatus = 'ACTIVE' | 'COMPLETED' | 'LEFT';

export interface Community {
	id: string;
	name: string;
	description: string | null;
	member_count: number;
	is_member: boolean;
	my_role: string | null;
	created_at: string;
}
export interface Challenge {
	id: string;
	name: string;
	description: string | null;
	visibility: Visibility;
	community_id: string | null;
	starts_on: string;
	ends_on: string;
	target_type: string;
	target_value: number;
	status: 'ACTIVE' | 'CANCELLED';
	phase: ChallengePhase;
	participant_count: number;
	can_manage: boolean;
	my_participation_status: string | null;
	my_invitation_id: string | null;
}
export interface LedgerEntry {
	local_date: string;
	status: 'DONE' | 'MISSED';
	counted: boolean;
	reason: 'COUNTED' | 'BEFORE_JOIN' | 'NOT_DONE';
	state_version: number;
}
export interface Progress {
	participation_id: string;
	challenge_id: string;
	habit_id: string;
	status: ParticipationStatus;
	progress: number;
	target_value: number;
	joined_at: string;
	freeze_at: string;
	finalized: boolean;
	completed_at: string | null;
	entries: LedgerEntry[];
}
export interface LeaderboardEntry {
	alias: string;
	progress: number;
	rank: number;
	is_me: boolean;
}
export interface Invitation {
	id: string;
	challenge_id: string;
	challenge_name: string | null;
	status: 'PENDING' | 'ACCEPTED' | 'DECLINED' | 'EXPIRED';
	created_at: string;
	expires_at: string;
}
export interface InvitationCreated {
	id: string;
	challenge_id: string;
	expires_at: string;
}
export interface InvitationDecision {
	result: 'ACCEPTED' | 'DECLINED';
	participation_id: string | null;
}
export interface CommunityMember {
	user_id: string;
	role: 'OWNER' | 'MEMBER';
	joined_at: string;
}

// ---- Integration --------------------------------------------------------------------------------
export type ConnectionStatus = 'ACTIVE' | 'REVOKED';
export type RawEventStatus = 'RECEIVED' | 'PROCESSED' | 'REJECTED' | 'RETRY' | 'DEAD';

export interface Partner {
	code: string;
	display_name: string;
	description: string;
	signature_scheme: string;
	max_payload_bytes: number;
}
export interface Connection {
	id: string;
	partner_code: string;
	status: ConnectionStatus;
	habit_id: string | null;
	habit_target: string | null;
	habit_unit: string | null;
	mapped_at: string | null;
	created_at: string;
	revoked_at: string | null;
}
export interface ConnectionCreated extends Connection {
	key_id: string;
	/** Shown exactly once at creation. Never persist or log. */
	signing_secret: string;
}
export interface RawEvent {
	id: string;
	connection_id: string;
	habit_id: string;
	external_event_id: string;
	status: RawEventStatus;
	outcome_code: string | null;
	activity_status: string | null;
	attempts: number;
	ingested_at: string;
	processed_at: string | null;
}

// ---- Analytics ----------------------------------------------------------------------------------
export interface Freshness {
	as_of_date: string;
	dashboard_version: number;
	summary_revision?: number | null;
	summary_updated_at?: string | null;
}
export interface DashboardHabit {
	habit_id: string;
	status: 'ACTIVE' | 'ARCHIVED' | 'UNKNOWN';
	/** Fraction 0..1 (null = no closed occurrences). */
	completion_rate?: number | null;
	/** Percentage 0..100 (null = insufficient history). */
	consistency_score?: number | null;
	current_streak: number;
	longest_streak: number;
	closed_today?: string | null;
}
export interface DashboardChallenge {
	challenge_id: string;
	status: ParticipationStatus;
	progress: number;
	target_value: number;
	finalized: boolean;
}
export interface AnalyticsDashboard {
	habits: DashboardHabit[];
	challenges: DashboardChallenge[];
	freshness: Freshness;
}
export interface Totals {
	closed: number;
	done: number;
	missed: number;
	rate?: number | null;
}
export interface WeekPoint {
	iso_week: string;
	week_start: string;
	closed: number;
	done: number;
	missed: number;
	/** Fraction 0..1; null = no closed occurrences that week (draw a gap, never zero). */
	rate?: number | null;
}
export interface HabitSummary {
	habit_id: string;
	status: 'ACTIVE' | 'ARCHIVED' | 'UNKNOWN';
	timezone: string;
	completion_rate?: number | null;
	consistency_score?: number | null;
	current_schedule_version_id?: string | null;
	streak: { current: number; longest: number; last_done_date?: string | null };
	totals: Totals;
	trend: WeekPoint[];
	freshness: Freshness;
}
export interface BucketCount {
	bucket: number;
	start_hour: number;
	done: number;
}
export interface WeekdayStat {
	iso_weekday: number;
	closed: number;
	done: number;
	missed: number;
	rate?: number | null;
}
export interface TimingProfile {
	habit_id: string;
	timezone: string;
	sample_size: number;
	window_from: string;
	window_to: string;
	bucket_counts: BucketCount[];
	weekdays: WeekdayStat[];
	freshness: Freshness;
}
export interface WeekCohort {
	iso_week: string;
	active_members: number;
	average_completion_rate?: number | null;
}
export interface Cohort {
	insufficient_cohort: boolean;
	min_cohort_size: number;
	scope?: string;
	participation_count?: number | null;
	this_week: WeekCohort;
	previous_week: WeekCohort;
	me: { iso_week: string; closed: number; rate?: number | null };
	top_streaks: { rank: number; current_streak: number; is_me: boolean }[];
}
export interface ChallengeAnalytics {
	challenge: {
		challenge_id: string;
		status: 'ACTIVE' | 'CANCELLED' | 'UNKNOWN';
		visibility: Visibility;
		starts_on?: string | null;
		ends_on?: string | null;
		target_value?: number | null;
	};
	participant_count: number;
	leaderboard: { rank: number; progress: number; is_me: boolean }[];
	me?: {
		status: ParticipationStatus;
		progress: number;
		target_value: number;
		rank?: number | null;
		finalized: boolean;
		reconciled: boolean;
	} | null;
	projection_version?: number | null;
}

// ---- Recommendation -----------------------------------------------------------------------------
export type RecommendationStatus =
	'ACTIVE' | 'ACCEPTING' | 'ACCEPTED' | 'DISMISSED' | 'STALE' | 'EXPIRED';
export type RecommendationType = 'TIMING_SHIFT' | 'FREQUENCY_REDUCTION' | 'FREQUENCY_INCREASE';
export interface ScheduleSnapshot {
	frequency: Frequency;
	timezone: string;
	weekdays: number[];
	window_start: string;
	window_end: string;
}
export interface Recommendation {
	id: string;
	habit_id: string;
	status: RecommendationStatus;
	type: RecommendationType;
	rule: 'R1' | 'R2' | 'R3';
	/** Ranking score; can exceed 1. NOT a probability. Do not render as a percentage. */
	confidence: number;
	explanation: string;
	evidence: Record<string, unknown>;
	original_schedule: ScheduleSnapshot;
	proposed_schedule: ScheduleSnapshot;
	observation_window: { as_of_date: string; from_date: string; to_date: string };
	source_schedule_version: number;
	algorithm_version: string;
	created_at: string;
	expires_at: string;
	decided_at: string | null;
	dismiss_reason?: string | null;
	stale_reason?: string | null;
	accepted_schedule_version?: number | null;
	effective_from?: string | null;
}
export interface RecommendationDetail extends Recommendation {
	history: {
		at: string;
		from_status: string | null;
		to_status: RecommendationStatus;
		reason: string | null;
	}[];
}
export type GenerateOutcome =
	'RECOMMENDED' | 'EXISTING' | 'INSUFFICIENT_HISTORY' | 'NO_QUALIFYING_RECOMMENDATION' | 'BLOCKED';
export interface GenerateResult {
	outcome: GenerateOutcome;
	message: string;
	reason?: string | null;
	recommendation?: Recommendation | null;
	needs?: {
		closed_required: number;
		closed_observed: number;
		done_required: number;
		done_observed: number;
	} | null;
	observation_window?: { as_of_date: string; from_date: string; to_date: string } | null;
	superseded_recommendation_id?: string | null;
}
export interface AcceptResult {
	recommendation: Recommendation;
	schedule_version_id: string;
	schedule_version: number;
	effective_from: string;
	replayed: boolean;
}
