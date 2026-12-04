import Link from "next/link";
import {currentAuthorizedAthlete} from "../../lib/account-access";
import {NotificationSections, type NotificationItem} from "../../components/notification-sections";

export default async function NotificationsPage({searchParams}: {searchParams: Promise<{page?: string}>}) {
  const access = await currentAuthorizedAthlete();
  const {page: requested} = await searchParams;
  const page = /^(?:[1-9][0-9]{0,2}|1000)$/.test(requested ?? "") ? Number(requested) : 1;
  const title = <h1>Известия</h1>;
  if (!access?.isOwner || !access.actorUserId) return <main className="activities-page notifications-page">{title}
    <p>Личните известия се виждат само в собствения профил.</p>
    <Link href="/account">Към профилите</Link>
  </main>;

  let data: {items: NotificationItem[]; more: boolean} | undefined;
  try {
    const base = process.env.ONFLOWS_API_BASE_URL;
    const token = process.env.ONFLOWS_SERVICE_TOKEN;
    if (base && token) {
      const url = new URL("/api/v2/athlete/notifications", base);
      url.searchParams.set("page", String(page));
      const response = await fetch(url, {
        cache: "no-store",
        headers: {Authorization: `Bearer ${token}`, "X-OnFlows-Athlete-Alias": access.athleteAlias, "X-OnFlows-Actor-Id": access.actorUserId},
        signal: AbortSignal.timeout(6000),
      });
      if (response.ok) {
        const payload = await response.json();
        if (Array.isArray(payload.items)) data = payload;
      }
    }
  } catch { /* Inbox errors must never block other sections. */ }
  return <main className="activities-page notifications-page">{title}
    {data ? <NotificationSections key={access.athleteAlias} items={data.items} /> :
      <p role="status">Известията временно не са достъпни. Опитай отново след малко.</p>}
    <div className="notifications-paging">
      {page > 1 && <Link href={`/notifications?page=${page - 1}`}>По-нови</Link>}
      {data?.more && page < 1000 && <Link href={`/notifications?page=${page + 1}`}>По-стари</Link>}
    </div>
  </main>;
}
