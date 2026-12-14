import { describe, expect, it } from "vitest";
import { canReferentDecide, pendingTasks, WF_IN_REFERENT } from "@/lib/lessonActions";

type Args = Parameters<typeof canReferentDecide>;

// 14/12/2026: the referent's response box vanished for the referent holding the lesson —
// it was handed over after approval, so no review row carried their id.
const lesson = { id: 5, status: "approved", createdBy: "c", assignedTo: "r2", workflowStatus: WF_IN_REFERENT };
const r2 = { id: "r2", role: "referent", assignedProjects: [] as number[] };

describe("the lesson's holder always gets the referent box", () => {
  it("even with no review row for them", () => {
    expect(canReferentDecide(lesson as unknown as Args[0], r2 as unknown as Args[1], [{ id: 1, lessonId: 5, referentId: "r1" }] as unknown as Args[2])).toBe(true);
    const t = pendingTasks(r2 as unknown as Args[1], [lesson] as unknown as Args[0][], [], []);
    expect(t).toEqual([{ kind: "referent_decide", lessonId: 5, rowId: undefined }]);
  });
  it("another referent without a row still does not", () => {
    expect(canReferentDecide(lesson as unknown as Args[0], { id: "r3", role: "referent" } as unknown as Args[1], [])).toBe(false);
  });
});
