import { Link } from "react-router-dom";
import { Settings } from "lucide-react";
import { Button } from "@/components/ui/button";

export function Header() {
  return (
    <header className="border-b">
      <div className="container mx-auto max-w-4xl flex items-center justify-between px-4 h-14">
        <Link to="/" className="flex items-center gap-2">
          <img src="/favicon.svg" alt="" className="h-7 w-7" />
          <span className="text-lg font-semibold tracking-tight">SLean</span>
          <span className="hidden sm:inline text-sm text-muted-foreground">
            step-by-step Lean 4 proof checking
          </span>
        </Link>
        <Button variant="ghost" size="icon" asChild>
          <Link to="/settings" aria-label="Settings">
            <Settings className="h-5 w-5" />
          </Link>
        </Button>
      </div>
    </header>
  );
}
