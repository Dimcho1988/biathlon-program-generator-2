import { currentAthleteAlias } from "./athlete-session";
import { createClient } from "./supabase/server";
import { cache } from "react";

export const ACCOUNT_ROLES = ["ADMIN", "HEAD_COACH", "COACH", "ATHLETE"] as const;
export type AccountRole = typeof ACCOUNT_ROLES[number];

type ProfileRow = { user_id: string; display_name: string };
type UserAthleteRow = { user_id: string; athlete_alias: string; is_owner: boolean };
type RosterRow = UserAthleteRow & { provider_id: string | null; hidden: boolean };
type OrganizationRow = { id: string; name: string; slug: string };
type MembershipRow = {
  organization_id: string;
  user_id: string;
  role: AccountRole;
  status: "INVITED" | "ACTIVE" | "SUSPENDED" | "LEFT";
};
type AssignmentRow = {
  organization_id: string;
  coach_user_id: string;
  athlete_user_id: string;
  can_edit_plan: boolean;
};
type SharingGrantRow = {
  owner_user_id: string;
  viewer_user_id: string;
  edit_plan: boolean;
  view_plan?: boolean;
  view_recovery?: boolean;
};
type InviteRow = {
  designated_coach_user_id: string | null;
  accepted_by_user_id: string | null;
  id: string;
  inviter_user_id: string;
  invitee_email: string;
  organization_id: string | null;
  membership_role: AccountRole | null;
  status: "PENDING" | "ACCEPTED" | "DECLINED" | "REVOKED" | "EXPIRED";
  expires_at: string;
  created_at: string;
};

export interface AccessibleAthlete {
  canViewPlan?: boolean;
  userId: string;
  athleteAlias: string;
  providerId?: string | null;
  hidden?: boolean;
  displayName: string;
  isOwner: boolean;
  canEditPlan: boolean;
}

export interface AccountMembership {
  organizationId: string;
  organizationName: string;
  organizationSlug: string;
  role: AccountRole;
}

export interface OrganizationMember {
  organizationId: string;
  userId: string;
  displayName: string;
  role: AccountRole;
  status: MembershipRow["status"];
}

export interface CoachAthleteAssignment {
  organizationId: string;
  coachUserId: string;
  athleteUserId: string;
  canEditPlan: boolean;
}

export interface AccountInvite {
  coachId?: string | null;
  accepted?: boolean;
  intervalsConnected?: boolean;
  id: string;
  inviterUserId: string;
  inviteeEmail: string;
  organizationId: string;
  organizationName: string;
  role: AccountRole;
  expiresAt: string;
  incoming: boolean;
}

export interface AccountWorkspace {
  userId: string;
  displayName: string | null;
  roles: AccountRole[];
  memberships: AccountMembership[];
  accessibleAthletes: AccessibleAthlete[];
  members: OrganizationMember[];
  assignments: CoachAthleteAssignment[];
  invites: AccountInvite[];
}

// Optional in the structural type for existing consumers; new plan surfaces
// require === true. The real authorization result always sets this property.
export type CurrentAthleteAccess = AccessibleAthlete & { actorUserId: string; canViewRecovery: boolean; canViewPlan?: boolean };

export function canViewAthletePlan(userId: string, athleteUserId: string, memberships: MembershipRow[], assignments: AssignmentRow[], grants: SharingGrantRow[]) {
  if (userId === athleteUserId || grants.some(grant => grant.owner_user_id === athleteUserId
    && grant.viewer_user_id === userId && grant.view_plan === true)) return true;
  return memberships.some(athlete => athlete.user_id === athleteUserId
    && athlete.role === "ATHLETE" && athlete.status === "ACTIVE"
    && memberships.some(viewer => viewer.user_id === userId
      && viewer.organization_id === athlete.organization_id && viewer.status === "ACTIVE"
      && (["ADMIN", "HEAD_COACH"].includes(viewer.role)
        || (viewer.role === "COACH" && assignments.some(assignment =>
          assignment.organization_id === athlete.organization_id
          && assignment.coach_user_id === userId && assignment.athlete_user_id === athleteUserId)))));
}

export function canViewAthleteRecovery(userId:string, athleteUserId:string, memberships:MembershipRow[], assignments:AssignmentRow[], grants:SharingGrantRow[]) {
  if (userId===athleteUserId || grants.some(g=>g.owner_user_id===athleteUserId && g.viewer_user_id===userId && g.view_recovery===true)) return true;
  return memberships.some(a=>a.user_id===athleteUserId && a.role==="ATHLETE" && a.status==="ACTIVE"
    && memberships.some(c=>c.user_id===userId && c.organization_id===a.organization_id && c.status==="ACTIVE"
      && (["ADMIN","HEAD_COACH"].includes(c.role) || (c.role==="COACH" && assignments.some(s=>s.organization_id===a.organization_id && s.coach_user_id===userId && s.athlete_user_id===athleteUserId)))));
}

const uniqueRoles = (roles: AccountRole[]) => ACCOUNT_ROLES.filter((role) => roles.includes(role));

export const canEditAthlete = ({
  userId,
  athleteUserId,
  isOwner,
  memberships,
  assignments,
  sharingGrants,
}: {
  userId: string;
  athleteUserId: string;
  isOwner: boolean;
  memberships: MembershipRow[];
  assignments: AssignmentRow[];
  sharingGrants: SharingGrantRow[];
}) => {
  if (isOwner && athleteUserId === userId) return true;
  if (sharingGrants.some((grant) => grant.owner_user_id === athleteUserId && grant.viewer_user_id === userId && grant.edit_plan))
    return true;
  const athleteOrganizations = new Set(memberships
    .filter((membership) => membership.user_id === athleteUserId && membership.role === "ATHLETE" && membership.status === "ACTIVE")
    .map((membership) => membership.organization_id));
  if (memberships.some((membership) => membership.user_id === userId
    && membership.status === "ACTIVE"
    && ["ADMIN", "HEAD_COACH"].includes(membership.role)
    && athleteOrganizations.has(membership.organization_id))) return true;
  return assignments.some((assignment) => assignment.coach_user_id === userId
    && assignment.athlete_user_id === athleteUserId
    && assignment.can_edit_plan
    && athleteOrganizations.has(assignment.organization_id)
    && memberships.some(membership => membership.user_id === userId
      && membership.organization_id === assignment.organization_id
      && membership.role === "COACH" && membership.status === "ACTIVE"));
};

export const roleLabel = (role: AccountRole) => ({
  ADMIN: "Администратор",
  HEAD_COACH: "Главен треньор",
  COACH: "Треньор",
  ATHLETE: "Спортист",
})[role];

export async function loadAccountWorkspace(): Promise<AccountWorkspace | null> {
  const supabase = await createClient({ requestTimeoutMs: 10_000 });
  const { data: claimsData } = await supabase.auth.getClaims();
  const userId = claimsData?.claims?.sub;
  if (!userId) return null;

  const [profilesResult, athletesResult, organizationsResult, membershipsResult, assignmentsResult, sharingResult, invitesResult] = await Promise.all([
    supabase.from("onflows_profiles").select("user_id, display_name"),
    supabase.rpc("read_onflows_roster"),
    supabase.from("onflows_organizations").select("id, name, slug"),
    supabase.from("onflows_organization_memberships").select("organization_id, user_id, role, status"),
    supabase.from("onflows_coach_athlete_assignments").select("organization_id, coach_user_id, athlete_user_id, can_edit_plan"),
    supabase.from("onflows_sharing_grants").select("owner_user_id, viewer_user_id, edit_plan, view_plan"),
    supabase.from("onflows_connection_invites")
      .select("id, inviter_user_id, invitee_email, organization_id, membership_role, status, expires_at, created_at, designated_coach_user_id, accepted_by_user_id")
      .or(`and(status.eq.PENDING,expires_at.gt.${new Date().toISOString()}),and(status.eq.ACCEPTED,designated_coach_user_id.not.is.null,inviter_user_id.eq.${userId})`)
      .order("created_at", { ascending: false }),
  ]);

  const firstError = [profilesResult, athletesResult, organizationsResult, membershipsResult, assignmentsResult, sharingResult, invitesResult]
    .find((result) => result.error)?.error;
  if (firstError) throw new Error("Ролевият профил временно не е достъпен.", { cause: firstError });

  const profiles = (profilesResult.data ?? []) as ProfileRow[];
  const athletes = (athletesResult.data ?? []) as RosterRow[];
  const organizations = (organizationsResult.data ?? []) as OrganizationRow[];
  const memberships = (membershipsResult.data ?? []) as MembershipRow[];
  const assignments = (assignmentsResult.data ?? []) as AssignmentRow[];
  const sharingGrants = (sharingResult.data ?? []) as SharingGrantRow[];
  const invites = (invitesResult.data ?? []) as InviteRow[];
  const profileNames = new Map(profiles.map((profile) => [profile.user_id, profile.display_name]));
  const connectedUsers = new Set(athletes.filter(a => a.is_owner && a.provider_id).map(a => a.user_id));
  const organizationsById = new Map(organizations.map((organization) => [organization.id, organization]));
  const ownMemberships = memberships.filter((membership) => membership.user_id === userId && membership.status === "ACTIVE");
  const roles = uniqueRoles([
    ...ownMemberships.map((membership) => membership.role),
    ...(athletes.some((athlete) => athlete.user_id === userId && athlete.is_owner) ? ["ATHLETE" as const] : []),
  ]);

  return {
    userId,
    displayName: profileNames.get(userId) ?? null,
    roles,
    memberships: ownMemberships.flatMap((membership) => {
      const organization = organizationsById.get(membership.organization_id);
      return organization ? [{
        organizationId: organization.id,
        organizationName: organization.name,
        organizationSlug: organization.slug,
        role: membership.role,
      }] : [];
    }),
    accessibleAthletes: athletes.map((athlete) => ({
      canViewPlan: athlete.is_owner && canViewAthletePlan(userId, athlete.user_id, memberships, assignments, sharingGrants),
      userId: athlete.user_id,
      athleteAlias: athlete.athlete_alias,
      providerId: athlete.provider_id,
      hidden: athlete.hidden,
      displayName: profileNames.get(athlete.user_id) ?? "Спортист",
      isOwner: athlete.user_id === userId && athlete.is_owner,
      canEditPlan: canEditAthlete({
        userId,
        athleteUserId: athlete.user_id,
        isOwner: athlete.is_owner,
        memberships,
        assignments,
        sharingGrants,
      }),
    })).sort((left, right) => left.displayName.localeCompare(right.displayName, "bg")),
    members: memberships.map((membership) => ({
      organizationId: membership.organization_id,
      userId: membership.user_id,
      displayName: profileNames.get(membership.user_id) ?? "Потребител",
      role: membership.role,
      status: membership.status,
    })),
    assignments: assignments.map((assignment) => ({
      organizationId: assignment.organization_id,
      coachUserId: assignment.coach_user_id,
      athleteUserId: assignment.athlete_user_id,
      canEditPlan: assignment.can_edit_plan,
    })),
    invites: invites.flatMap((invite) => {
      if (!invite.organization_id || !invite.membership_role) return [];
      const organization = organizationsById.get(invite.organization_id);
      if (!organization) return [];
      return [{
        id: invite.id,
        inviterUserId: invite.inviter_user_id,
        coachId: invite.designated_coach_user_id,
        accepted: invite.status === "ACCEPTED",
        intervalsConnected: invite.accepted_by_user_id !== null && connectedUsers.has(invite.accepted_by_user_id),
        inviteeEmail: invite.invitee_email,
        organizationId: invite.organization_id,
        organizationName: organization.name,
        role: invite.membership_role,
        expiresAt: invite.expires_at,
        incoming: invite.inviter_user_id !== userId,
      }];
    }),
  };
}

// Share authorization between the persistent shell and page during one render.
// React invalidates this cache for every server request; access is never global.
export const currentAuthorizedAthlete = cache(async (): Promise<CurrentAthleteAccess | null> => {
  const startedAt = Date.now();
  const athleteAlias = await currentAthleteAlias();
  if (!athleteAlias) return null;
  try {
    const supabase = await createClient({ requestTimeoutMs: 7_500 });
    const { data: claimsData } = await supabase.auth.getClaims();
    if (!claimsData?.claims?.sub) return null;
    const { data: athlete, error } = await supabase.from("onflows_user_athletes")
      .select("user_id, athlete_alias, is_owner")
      .eq("athlete_alias", athleteAlias)
      .maybeSingle<UserAthleteRow>();
    if (error || !athlete) return null;
    // Verified ownership grants all three permissions independently of team
    // memberships, assignments and sharing. Other viewers still read the
    // current authorization graph on every request.
    const isOwner = athlete.user_id === claimsData.claims.sub && athlete.is_owner === true;
    const ownerAccess = { data: [], error: null };
    const [profileResult, membershipsResult, assignmentsResult, sharingResult] = await Promise.all([
      supabase.from("onflows_profiles")
        .select("display_name")
        .eq("user_id", athlete.user_id)
        .maybeSingle<{ display_name: string }>(),
      isOwner ? ownerAccess : supabase.from("onflows_organization_memberships")
        .select("organization_id, user_id, role, status"),
      isOwner ? ownerAccess : supabase.from("onflows_coach_athlete_assignments")
        .select("organization_id, coach_user_id, athlete_user_id, can_edit_plan"),
      isOwner ? ownerAccess : supabase.from("onflows_sharing_grants")
        .select("owner_user_id, viewer_user_id, edit_plan, view_plan, view_recovery"),
    ]);
    if (membershipsResult.error || assignmentsResult.error || sharingResult.error) return null;
    return {
      actorUserId: claimsData.claims.sub,
      canViewPlan: canViewAthletePlan(claimsData.claims.sub, athlete.user_id,
        (membershipsResult.data ?? []) as MembershipRow[], (assignmentsResult.data ?? []) as AssignmentRow[], (sharingResult.data ?? []) as SharingGrantRow[]),
      canViewRecovery: canViewAthleteRecovery(claimsData.claims.sub, athlete.user_id,
        (membershipsResult.data??[]) as MembershipRow[], (assignmentsResult.data??[]) as AssignmentRow[], (sharingResult.data??[]) as SharingGrantRow[]),
      userId: athlete.user_id,
      athleteAlias: athlete.athlete_alias,
      displayName: profileResult.data?.display_name ?? "Спортист",
      isOwner,
      canEditPlan: canEditAthlete({
        userId: claimsData.claims.sub,
        athleteUserId: athlete.user_id,
        isOwner: athlete.is_owner,
        memberships: (membershipsResult.data ?? []) as MembershipRow[],
        assignments: (assignmentsResult.data ?? []) as AssignmentRow[],
        sharingGrants: (sharingResult.data ?? []) as SharingGrantRow[],
      }),
    };
  } catch {
    return null;
  } finally {
    const elapsed = Date.now() - startedAt;
    if (elapsed >= 1000) console.info(`onflows_access_read elapsed_ms=${elapsed}`);
  }
});

export async function currentAccountRoles(): Promise<AccountRole[]> {
  try {
    const supabase = await createClient({ requestTimeoutMs: 7_500 });
    const { data: claimsData } = await supabase.auth.getClaims();
    const userId = claimsData?.claims?.sub;
    if (!userId) return [];
    const [membershipsResult, athletesResult] = await Promise.all([
      supabase.from("onflows_organization_memberships")
        .select("role")
        .eq("user_id", userId)
        .eq("status", "ACTIVE"),
      supabase.from("onflows_user_athletes")
        .select("is_owner")
        .eq("user_id", userId)
        .eq("is_owner", true),
    ]);
    if (membershipsResult.error || athletesResult.error) return [];
    const membershipRoles = (membershipsResult.data ?? []) as Array<{ role: AccountRole }>;
    return uniqueRoles([
      ...membershipRoles.map((membership) => membership.role),
      ...((athletesResult.data?.length ?? 0) > 0 ? ["ATHLETE" as const] : []),
    ]);
  } catch {
    return [];
  }
}
