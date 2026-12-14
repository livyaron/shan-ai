/**
 * Which lessons a user sees by default, and when "all lessons" is on — the one
 * rule for the computer's lessons page and the phone list (PLAN-lessons-mobile.md M2).
 *
 * - admin / viewer: the whole organisation.
 * - referent: lessons in their handling (assigned to them), distributed to them, and their own.
 * - everyone else: lessons they created, assigned to them, or distributed to a project they manage.
 * (14/12/2026: a referent's lessons in handling showed only after a filter — the default is
 *  "what is in my handling".)
 * "הכול" widens it to every lesson; a viewer always sees all and has no toggle.
 * Drafts of other users never arrive here — the provider already filtered them.
 */

interface UserLike {
  id: string;
  role: string;
}

interface LessonLike {
  id: number;
  createdBy: string;
  assignedTo?: string | null;
  distributedToReferents?: string[];
  distributedTo?: number[];
}

export const seesEverything = (user: UserLike): boolean => user.role === "admin" || user.role === "viewer";

/** A viewer has nothing to toggle; an admin already sees everything. */
export const canToggleScope = (user: UserLike): boolean => !seesEverything(user);

/** `managedProjectIds`: projects whose manager is this user (managerId, not assignedProjects). */
export const myScope = <L extends LessonLike>(lessons: L[], user: UserLike, managedProjectIds: number[] = []): L[] => {
  if (seesEverything(user)) return lessons;
  const mine = (l: L) => l.createdBy === user.id || l.assignedTo === user.id;
  if (user.role === "referent") {
    return lessons.filter((l) => mine(l) || !!l.distributedToReferents?.includes(user.id));
  }
  return lessons.filter((l) => mine(l) || !!l.distributedTo?.some((p) => managedProjectIds.includes(p)));
};

export const scopedLessons = <L extends LessonLike>(lessons: L[], user: UserLike, showAll: boolean, managedProjectIds: number[] = []): L[] =>
  showAll && user.role !== "viewer" ? lessons : myScope(lessons, user, managedProjectIds);
