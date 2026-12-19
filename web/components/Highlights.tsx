import React from "react";
import { PlayerAggregateRecord } from "@/lib/models";
import { LeaderboardCategory } from "@/lib/stats";

const FIELD: Record<string, keyof PlayerAggregateRecord> = {
  Goals: "goals",
  Assists: "assists",
  "G/A": "ga",
  Wins: "wins",
  Losses: "losses",
  Draws: "draws",
  "Win Rate": "win_rate",
  "Matches Played": "matches_played",
  GPG: "gpg",
  APG: "apg",
  "G/A Per Game": "gapg",
  Hattricks: "hattricks",
  "Clean Sheets": "clean_sheets",
};

const MEDALS = [
  { ring: "border-amber-300/60", glow: "from-amber-400/25", text: "text-amber-300", order: "sm:order-2", lift: "sm:pt-7 sm:pb-6" },
  { ring: "border-slate-300/40", glow: "from-slate-300/15", text: "text-slate-200", order: "sm:order-1", lift: "sm:mt-5" },
  { ring: "border-orange-400/40", glow: "from-orange-500/20", text: "text-orange-300", order: "sm:order-3", lift: "sm:mt-8" },
];

export function StatTiles({ matches, players }: { matches: number; players: PlayerAggregateRecord[] }) {
  const goals = players.reduce((sum, p) => sum + p.goals, 0);
  const scorer = [...players].sort((a, b) => b.goals - a.goals)[0];
  // Ignore one-off players so a single win does not read as a 100% record.
  const regulars = players.filter((p) => p.matches_played >= 3);
  const winner = [...(regulars.length ? regulars : players)].sort((a, b) => b.win_rate - a.win_rate)[0];
  const tiles = [
    { label: "Matches played", value: matches, note: "all time", tone: "text-emerald-300" },
    { label: "Goals scored", value: goals, note: matches ? `${(goals / matches).toFixed(1)} per match` : "", tone: "text-sky-300" },
    { label: "Top scorer", value: scorer?.player ?? "-", note: scorer ? `${scorer.goals} goals` : "", tone: "text-amber-300" },
    { label: "Best win rate", value: winner?.player ?? "-", note: winner ? `${winner.win_rate}%` : "", tone: "text-violet-300" },
  ];

  return (
    <dl className="grid grid-cols-2 lg:grid-cols-4 gap-3">
      {tiles.map((t) => (
        <div key={t.label} className="panel px-4 py-3">
          <dt className="text-[11px] font-semibold uppercase tracking-[0.16em] text-slate-400">{t.label}</dt>
          <dd className={`font-display text-3xl font-extrabold uppercase leading-tight truncate ${t.tone}`}>{t.value}</dd>
          <dd className="text-xs text-slate-400">{t.note}</dd>
        </div>
      ))}
    </dl>
  );
}

export function Podium({ rows, category }: { rows: PlayerAggregateRecord[]; category: LeaderboardCategory }) {
  if (rows.length < 3) return null;
  return (
    <ol aria-label={`Top three by ${category}`} className="grid sm:grid-cols-3 gap-3 items-start">
      {rows.slice(0, 3).map((r, i) => {
        const m = MEDALS[i];
        return (
          <li
            key={r.player}
            className={`rounded-2xl border ${m.ring} bg-gradient-to-b ${m.glow} to-slate-900/60 p-4 text-center ${m.order} ${m.lift}`}
          >
            <div className={`font-display text-lg font-bold ${m.text}`}>#{i + 1}</div>
            <div className="font-display text-2xl font-extrabold uppercase tracking-wide truncate">{r.player}</div>
            <div className={`font-display text-5xl font-black leading-none mt-1 ${m.text}`}>
              {String(r[FIELD[category] ?? "goals"])}
              {category === "Win Rate" ? "%" : ""}
            </div>
            <div className="text-[11px] uppercase tracking-[0.16em] text-slate-300 mt-1">{category}</div>
          </li>
        );
      })}
    </ol>
  );
}
