/**
 * Reports: the management pack and the operational reports, the runs kept and delivered,
 * schedules, and the month-end close.
 */

import { useQuery } from "@tanstack/react-query";

import { api } from "@/api/client";
import { Tabs } from "@/components/primitives";
import { ContextBar, PageHeading, WorkSurface } from "@/components/shell";
import { useSession } from "@/lib/session";
import { useView } from "@/lib/view";
import { OrderFiles } from "@/modules/finance/OrderFiles";

import { Inbox, Saved } from "./Archive";
import { PeriodClose } from "./PeriodClose";
import { Runner } from "./Runner";
import { Schedules } from "./Schedules";

type View = "reports" | "orders" | "saved" | "inbox" | "schedules" | "close";
const NAMES = ["reports", "orders", "saved", "inbox", "schedules", "close"] as const;

export function Reports() {
  const { can } = useSession();
  const [view, setView] = useView<View>(NAMES, "reports");
  const inbox = useQuery({ queryKey: ["reports", "inbox"], queryFn: api.reports.inbox });
  const unread = (inbox.data ?? []).filter((item) => !item.read_at).length;
  const items: { id: View; label: string }[] = [
    { id: "reports", label: "Reports" },
    ...(can("report.view") ? [{ id: "orders" as View, label: "Orders" }] : []),
    { id: "saved", label: "Saved" },
    { id: "inbox", label: unread ? `Inbox (${unread})` : "Inbox" },
    { id: "schedules", label: "Schedules" },
    ...(can("account.view") ? [{ id: "close" as View, label: "Period close" }] : []),
  ];
  const current = items.find((item) => item.id === view) ?? items[0]!;

  return (
    <>
      <ContextBar trail={["Reports", current.label.replace(/ \(\d+\)$/, "")]} />
      <WorkSurface>
        <PageHeading title="Reports" />
        <Tabs items={items} active={view} onChange={setView} />
        {view === "reports" ? <Runner /> : null}
        {view === "orders" ? <OrderFiles /> : null}
        {view === "saved" ? <Saved /> : null}
        {view === "inbox" ? <Inbox /> : null}
        {view === "schedules" ? <Schedules /> : null}
        {view === "close" ? <PeriodClose /> : null}
      </WorkSurface>
    </>
  );
}
