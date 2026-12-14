import { ChevronLeft, ChevronRight } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card";
import { pageImageUrl } from "@/lib/api";

/**
 * Left half of the split view: the original scanned page.
 * Shared by the review tab and the confirmation screen.
 */
export function PageImagePanel({
  jobId,
  page,
  totalPages,
  onPageChange,
}: {
  jobId: string;
  page: number;
  totalPages: number;
  onPageChange?: (page: number) => void;
}) {
  return (
    <Card>
      <CardHeader className="py-3 px-4 flex flex-row items-center justify-between">
        <CardTitle className="text-sm font-medium text-muted-foreground">
          Original (Page {page}
          {totalPages > 1 ? ` of ${totalPages}` : ""})
        </CardTitle>
        {onPageChange && totalPages > 1 && (
          <div className="flex gap-1">
            <Button
              variant="outline"
              size="sm"
              onClick={() => onPageChange(page - 1)}
              disabled={page <= 1}
              aria-label="Previous page"
            >
              <ChevronLeft className="h-4 w-4" />
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => onPageChange(page + 1)}
              disabled={page >= totalPages}
              aria-label="Next page"
            >
              <ChevronRight className="h-4 w-4" />
            </Button>
          </div>
        )}
      </CardHeader>
      <CardContent className="p-2">
        <div className="overflow-auto max-h-[70vh] rounded border bg-muted/30">
          <img
            src={pageImageUrl(jobId, page)}
            alt={`Original page ${page}`}
            className="w-full h-auto"
          />
        </div>
      </CardContent>
    </Card>
  );
}
