import { Suspense } from "react";
import { Board } from "@/components/App";

export default function BoardPage() {
  // useSearchParams needs a Suspense boundary on a statically rendered page.
  return (
    <Suspense fallback={null}>
      <Board />
    </Suspense>
  );
}
