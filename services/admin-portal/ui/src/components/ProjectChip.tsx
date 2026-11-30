import { chipText, projectAccent, type ProjectLabel } from "../lib/engines";

/**
 * Small pill chip for a portfolio project: "P1 · Pipeline".
 * Carries the project's stable PROJECT_COLORS accent as a leading dot,
 * accent text, and a very light color-mix tint — muted, so it sits
 * quietly on any Cool Mist surface (Fabric matrix/drawer, Taxonomies).
 */
export function ProjectChip({
  project,
  title,
}: {
  project: ProjectLabel;
  title?: string;
}) {
  const accent = projectAccent(project.num);
  return (
    <span
      className="pill whitespace-nowrap"
      title={title}
      style={{
        gap: 6,
        color: accent,
        background: `color-mix(in srgb, ${accent} 8%, transparent)`,
        borderColor: `color-mix(in srgb, ${accent} 26%, transparent)`,
      }}
    >
      <i
        aria-hidden
        style={{
          width: 6,
          height: 6,
          borderRadius: "50%",
          background: accent,
          flexShrink: 0,
        }}
      />
      {chipText(project)}
    </span>
  );
}
