import { Suspense } from "react";
import { DeskPage } from "@/components/desk/Desk";

export default function Desk() {
  // useSearchParams needs a Suspense boundary on a statically rendered page.
  return (
    <Suspense fallback={null}>
      <DeskPage />
    </Suspense>
  );
}
