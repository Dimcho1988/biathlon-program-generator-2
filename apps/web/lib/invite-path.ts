const inviteUuid = /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/i;

export const INVITE_RETURN_COOKIE = "onflows-invite-return";

export function invitePath(id: unknown): string | null {
  return typeof id === "string" && inviteUuid.test(id) ? `/join/${id}` : null;
}
