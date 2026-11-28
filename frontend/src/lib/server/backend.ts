import { ApiError, createApiClient, type FetchLike, type ServiceSlug } from '$lib/api/client';
import type {
	AcceptResult,
	AnalyticsDashboard,
	ActivityLog,
	Challenge,
	ChallengeAnalytics,
	Cohort,
	Community,
	CommunityMember,
	Connection,
	ConnectionCreated,
	GenerateResult,
	Habit,
	HabitSummary,
	InviteCreated,
	InviteOut,
	Invitation,
	InvitationCreated,
	InvitationDecision,
	LeaderboardEntry,
	LogResult,
	MissedResult,
	Occurrence,
	Partner,
	Progress,
	RawEvent,
	Recommendation,
	RecommendationDetail,
	ScheduleIn,
	ScheduleVersion,
	TenantDetail,
	TenantMember,
	TimingProfile,
	TokenResponse,
	UserOut,
	Visibility
} from '$lib/api/types';
import { serviceUrl } from './config';

/**
 * The ONLY gateway from SvelteKit server code to the six backend APIs.
 *
 * Not a proxy: every operation is a fixed, typed call to a fixed service with a fixed path template.
 * The browser never supplies a URL, host, service name or path. Identifiers interpolated into paths
 * are validated as UUIDs first, so no `../`, query or host injection is possible. Tenant and user
 * identity are never sent: the services derive them from the bearer token.
 */

const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/i;
export const isUuid = (v: unknown): v is string => typeof v === 'string' && UUID.test(v);

/** A malformed identifier is, from the user's view, an item that does not exist. */
function id(v: string): string {
	if (!isUuid(v)) {
		throw new ApiError(
			404,
			{ type: 'about:blank', title: 'Not Found', status: 404, code: 'INVALID_ID' },
			'Not Found'
		);
	}
	return v.toLowerCase();
}

export interface BackendContext {
	token?: string;
	correlationId?: string;
	fetch?: FetchLike;
	/** Test seam: replace service base URLs. */
	baseUrl?: (slug: ServiceSlug) => string;
}

const IDEMPOTENCY_KEY = /^[A-Za-z0-9._:-]{8,128}$/;

export function createBackend(ctx: BackendContext = {}) {
	const clients = new Map<ServiceSlug, ReturnType<typeof createApiClient>>();
	const client = (slug: ServiceSlug) => {
		let c = clients.get(slug);
		if (!c) {
			c = createApiClient({
				baseUrl: (ctx.baseUrl ?? serviceUrl)(slug),
				fetch: ctx.fetch,
				timeoutMs: slug === 'recommendation' ? 20000 : 8000
			});
			clients.set(slug, c);
		}
		return c;
	};
	const headers = (extra: Record<string, string> = {}): Record<string, string> => ({
		...(ctx.token ? { authorization: `Bearer ${ctx.token}` } : {}),
		...(ctx.correlationId ? { 'x-correlation-id': ctx.correlationId } : {}),
		...extra
	});
	const key = (k: string) => {
		if (!IDEMPOTENCY_KEY.test(k)) throw new Error('invalid idempotency key');
		return k;
	};

	const user = client('user');
	const activity = client('activity');
	const challenge = client('challenge');
	const integration = client('integration');
	const analytics = client('analytics');
	const recommendation = client('recommendation');

	return {
		user: {
			login: (email: string, password: string) =>
				user.post<TokenResponse>('/api/user/v1/auth/login', {
					body: { email, password },
					headers: headers()
				}),
			registerNewTenant: (b: {
				email: string;
				password: string;
				display_name: string;
				timezone: string;
				tenant_name: string;
			}) =>
				user.post<{ user: UserOut }>('/api/user/v1/auth/register', {
					body: {
						email: b.email,
						password: b.password,
						display_name: b.display_name,
						timezone: b.timezone,
						tenant: { mode: 'create', name: b.tenant_name }
					},
					headers: headers()
				}),
			registerWithInvite: (b: {
				email: string;
				password: string;
				display_name: string;
				timezone: string;
				invite_token: string;
			}) =>
				user.post<{ user: UserOut }>('/api/user/v1/auth/register', {
					body: {
						email: b.email,
						password: b.password,
						display_name: b.display_name,
						timezone: b.timezone,
						tenant: { mode: 'join', invite_token: b.invite_token }
					},
					headers: headers()
				}),
			me: () => user.get<UserOut>('/api/user/v1/users/me', { headers: headers() }),
			tenant: () => user.get<TenantDetail>('/api/user/v1/tenants/me', { headers: headers() }),
			members: () =>
				user.get<TenantMember[]>('/api/user/v1/tenants/me/members', { headers: headers() }),
			invites: () =>
				user.get<InviteOut[]>('/api/user/v1/tenants/me/invites', { headers: headers() }),
			createInvite: () =>
				user.post<InviteCreated>('/api/user/v1/tenants/me/invites', { headers: headers() })
		},

		activity: {
			habits: (status?: 'ACTIVE' | 'ARCHIVED') =>
				activity.get<Habit[]>('/api/activity/v1/habits', {
					query: { status },
					headers: headers()
				}),
			habit: (habitId: string) =>
				activity.get<Habit>(`/api/activity/v1/habits/${id(habitId)}`, { headers: headers() }),
			createHabit: (b: {
				name: string;
				description?: string | null;
				unit?: string;
				target_value?: number;
				integration_metric?: string | null;
				schedule: ScheduleIn;
			}) => activity.post<Habit>('/api/activity/v1/habits', { body: b, headers: headers() }),
			patchHabit: (
				habitId: string,
				b: { name?: string | null; description?: string | null; unit?: string | null }
			) =>
				activity.patch<Habit>(`/api/activity/v1/habits/${id(habitId)}`, {
					body: b,
					headers: headers()
				}),
			archiveHabit: (habitId: string) =>
				activity.post<Habit>(`/api/activity/v1/habits/${id(habitId)}/archive`, {
					headers: headers()
				}),
			changeSchedule: (habitId: string, schedule: ScheduleIn) =>
				activity.patch<ScheduleVersion>(`/api/activity/v1/habits/${id(habitId)}/schedule`, {
					body: schedule,
					headers: headers()
				}),
			scheduleVersions: (habitId: string) =>
				activity.get<ScheduleVersion[]>(
					`/api/activity/v1/habits/${id(habitId)}/schedule-versions`,
					{
						headers: headers()
					}
				),
			todayOccurrences: () =>
				activity.get<Occurrence[]>('/api/activity/v1/occurrences/today', { headers: headers() }),
			occurrences: (habitId: string, from: string, to: string) =>
				activity.get<Occurrence[]>(`/api/activity/v1/habits/${id(habitId)}/occurrences`, {
					query: { from, to },
					headers: headers()
				}),
			logs: (habitId: string, limit = 20) =>
				activity.get<ActivityLog[]>(`/api/activity/v1/habits/${id(habitId)}/logs`, {
					query: { limit },
					headers: headers()
				}),
			log: (
				habitId: string,
				idempotencyKey: string,
				b: { value?: number | string | null; note?: string | null; logged_at?: string | null }
			) =>
				activity.post<LogResult>(`/api/activity/v1/habits/${id(habitId)}/logs`, {
					body: b,
					headers: headers({ 'idempotency-key': key(idempotencyKey) })
				}),
			markMissed: (occurrenceId: string) =>
				activity.post<MissedResult>(`/api/activity/v1/occurrences/${id(occurrenceId)}/missed`, {
					headers: headers()
				})
		},

		challenge: {
			communities: () =>
				challenge.get<Community[]>('/api/challenge/v1/communities', { headers: headers() }),
			community: (communityId: string) =>
				challenge.get<Community>(`/api/challenge/v1/communities/${id(communityId)}`, {
					headers: headers()
				}),
			createCommunity: (b: { name: string; description?: string | null }) =>
				challenge.post<Community>('/api/challenge/v1/communities', { body: b, headers: headers() }),
			joinCommunity: (communityId: string) =>
				challenge.post<Community>(`/api/challenge/v1/communities/${id(communityId)}/join`, {
					headers: headers()
				}),
			leaveCommunity: (communityId: string) =>
				challenge.post<null>(`/api/challenge/v1/communities/${id(communityId)}/leave`, {
					headers: headers()
				}),
			communityMembers: (communityId: string) =>
				challenge.get<CommunityMember[]>(
					`/api/challenge/v1/communities/${id(communityId)}/members`,
					{ headers: headers() }
				),
			challenges: (scope: 'feed' | 'mine' | 'public' = 'feed', communityId?: string, limit = 100) =>
				challenge.get<Challenge[]>('/api/challenge/v1/challenges', {
					query: { scope, community_id: communityId ? id(communityId) : undefined, limit },
					headers: headers()
				}),
			challenge: (challengeId: string) =>
				challenge.get<Challenge>(`/api/challenge/v1/challenges/${id(challengeId)}`, {
					headers: headers()
				}),
			createChallenge: (b: {
				name: string;
				description?: string | null;
				visibility: Visibility;
				community_id?: string | null;
				starts_on: string;
				ends_on: string;
				target_value: number;
			}) =>
				challenge.post<Challenge>('/api/challenge/v1/challenges', { body: b, headers: headers() }),
			cancelChallenge: (challengeId: string) =>
				challenge.post<Challenge>(`/api/challenge/v1/challenges/${id(challengeId)}/cancel`, {
					headers: headers()
				}),
			join: (challengeId: string, habitId: string) =>
				challenge.post<Progress>(`/api/challenge/v1/challenges/${id(challengeId)}/join`, {
					body: { habit_id: id(habitId) },
					headers: headers()
				}),
			leave: (challengeId: string) =>
				challenge.post<null>(`/api/challenge/v1/challenges/${id(challengeId)}/leave`, {
					headers: headers()
				}),
			progress: (challengeId: string) =>
				challenge.get<Progress>(`/api/challenge/v1/challenges/${id(challengeId)}/progress`, {
					headers: headers()
				}),
			leaderboard: (challengeId: string, limit = 50) =>
				challenge.get<LeaderboardEntry[]>(
					`/api/challenge/v1/challenges/${id(challengeId)}/leaderboard`,
					{ query: { limit }, headers: headers() }
				),
			invitations: () =>
				challenge.get<Invitation[]>('/api/challenge/v1/invitations', { headers: headers() }),
			createInvitation: (challengeId: string, inviteeUserId: string) =>
				challenge.post<InvitationCreated>(
					`/api/challenge/v1/challenges/${id(challengeId)}/invitations`,
					{ body: { invitee_user_id: id(inviteeUserId) }, headers: headers() }
				),
			acceptInvitation: (invitationId: string, habitId: string) =>
				challenge.post<InvitationDecision>(
					`/api/challenge/v1/invitations/${id(invitationId)}/accept`,
					{ body: { habit_id: id(habitId) }, headers: headers() }
				),
			declineInvitation: (invitationId: string) =>
				challenge.post<InvitationDecision>(
					`/api/challenge/v1/invitations/${id(invitationId)}/decline`,
					{ headers: headers() }
				)
		},

		integration: {
			partners: () =>
				integration.get<Partner[]>('/api/integration/v1/partners', { headers: headers() }),
			connections: () =>
				integration.get<Connection[]>('/api/integration/v1/connections', { headers: headers() }),
			connection: (connectionId: string) =>
				integration.get<Connection>(`/api/integration/v1/connections/${id(connectionId)}`, {
					headers: headers()
				}),
			/** The response carries the one-time signing secret: the caller must not persist or log it. */
			connect: (partnerCode: string) =>
				integration.post<ConnectionCreated>('/api/integration/v1/connections', {
					body: { partner_code: partnerCode },
					headers: headers()
				}),
			mapHabit: (connectionId: string, habitId: string) =>
				integration.put<Connection>(`/api/integration/v1/connections/${id(connectionId)}/habit`, {
					body: { habit_id: id(habitId) },
					headers: headers()
				}),
			disconnect: (connectionId: string) =>
				integration.post<Connection>(
					`/api/integration/v1/connections/${id(connectionId)}/disconnect`,
					{ headers: headers() }
				),
			events: (opts: { connectionId?: string; status?: string; limit?: number } = {}) =>
				integration.get<RawEvent[]>('/api/integration/v1/events', {
					query: {
						connection_id: opts.connectionId ? id(opts.connectionId) : undefined,
						status: opts.status,
						limit: opts.limit ?? 25
					},
					headers: headers()
				})
		},

		analytics: {
			dashboard: () =>
				analytics.get<AnalyticsDashboard>('/api/analytics/v1/dashboard', { headers: headers() }),
			habitSummary: (habitId: string) =>
				analytics.get<HabitSummary>(`/api/analytics/v1/habits/${id(habitId)}/summary`, {
					headers: headers()
				}),
			timingProfile: (habitId: string) =>
				analytics.get<TimingProfile>(`/api/analytics/v1/habits/${id(habitId)}/timing-profile`, {
					headers: headers()
				}),
			cohort: () => analytics.get<Cohort>('/api/analytics/v1/cohort', { headers: headers() }),
			challengeProgress: (challengeId: string) =>
				analytics.get<ChallengeAnalytics>(
					`/api/analytics/v1/challenges/${id(challengeId)}/progress`,
					{ headers: headers() }
				)
		},

		recommendation: {
			generate: (habitId: string) =>
				recommendation.post<GenerateResult>('/api/recommendation/v1/recommendations/generate', {
					body: { habit_id: id(habitId) },
					headers: headers()
				}),
			list: (opts: { status?: string; habitId?: string; limit?: number } = {}) =>
				recommendation.get<Recommendation[]>('/api/recommendation/v1/recommendations', {
					query: {
						status: opts.status,
						habit_id: opts.habitId ? id(opts.habitId) : undefined,
						limit: opts.limit ?? 50
					},
					headers: headers()
				}),
			detail: (recommendationId: string) =>
				recommendation.get<RecommendationDetail>(
					`/api/recommendation/v1/recommendations/${id(recommendationId)}`,
					{ headers: headers() }
				),
			accept: (recommendationId: string) =>
				recommendation.post<AcceptResult>(
					`/api/recommendation/v1/recommendations/${id(recommendationId)}/accept`,
					{ headers: headers() }
				),
			dismiss: (recommendationId: string, reason?: string) =>
				recommendation.post<Recommendation>(
					`/api/recommendation/v1/recommendations/${id(recommendationId)}/dismiss`,
					{ body: reason ? { reason } : {}, headers: headers() }
				)
		}
	};
}

export type Backend = ReturnType<typeof createBackend>;
