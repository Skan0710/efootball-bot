export type MatchResult = "Home Win" | "Away Win" | "Draw" | "Win" | "Loss";

export interface PlayerStat {
  player: string;
  goals: number;
  assists: number;
  result: MatchResult;
}

export interface MatchRecord {
  match_id: string;
  played_at: string;
  result: MatchResult;
  submitted_by: string;
  screenshot_ref: string;
  notes: string;
  player_stats: PlayerStat[];
}

export interface PlayerCandidate {
  player: string;
  goals: number;
  assists: number;
}

export interface PlayerAggregateRecord {
  player: string;
  matches_played: number;
  goals: number;
  assists: number;
  ga: number;
  wins: number;
  losses: number;
  draws: number;
  win_rate: number;
  loss_rate: number;
  gpg: number;
  apg: number;
  gapg: number;
  hattricks: number;
  clean_sheets: number;
}

export const PLAYER_CANONICAL_MAP: Record<string, string> = {
  // Lilly
  lilly: "Lilly",
  lillym: "Lilly",
  lilym: "Lilly",
  maple: "Lilly",
  // Annie
  annie: "Annie",
  anniesynx: "Annie",
  // Son
  son: "Son",
  sonaka: "Son",
  naka: "Son",
  // Suri
  suri: "Suri",
  suribg: "Suri",
  suribg6: "Suri",
  // Skan
  skan: "Skan",
  skanrocky: "Skan",
  skanxprznt07: "Skan",
  // Azlan
  azlan: "Azlan",
  azlan19siuu: "Azlan",
  // Jonny
  jonny: "Jonny",
  jonnyh: "Jonny",
  itsjonnyh: "Jonny",
  itsjonaldinhoh: "Jonny",
  jonaldinho: "Jonny",
  jonaldinhoh: "Jonny",
  // Ashy
  ashy: "Ashy",
  mrashy21: "Ashy",
  // Roshan
  roshan: "Roshan",
  "16roshan": "Roshan",
  roshan16: "Roshan",
  // Ishaan
  ishaan: "Ishaan",
  yeehawww10: "Ishaan",
  yeehawww: "Ishaan",
  yeehaw: "Ishaan",
  // Harold
  harold: "Harold",
  haroldgk: "Harold",
  // Aakash
  aakash: "Aakash",
  aakashash11: "Aakash",
  aakashash: "Aakash",
  // Shallowe
  shallowe: "Shallowe",
  shallowegg: "Shallowe",
};

export const REGISTERED_PLAYERS: string[] = Array.from(
  new Set(Object.values(PLAYER_CANONICAL_MAP))
).sort((a, b) => a.localeCompare(b));

export function canonicalizePlayerName(name: string): string {
  if (!name) return "";
  const raw = name.trim();
  const clean = raw.replace(/[^a-zA-Z0-9]/g, "").toLowerCase();

  if (clean in PLAYER_CANONICAL_MAP) {
    return PLAYER_CANONICAL_MAP[clean];
  }

  if (clean.includes("ashy")) return "Ashy";
  if (clean.includes("roshan")) return "Roshan";
  if (clean.includes("yeehaw") || clean.includes("ishaan")) return "Ishaan";
  if (clean.includes("aakash")) return "Aakash";
  if (clean.includes("shallowe")) return "Shallowe";
  if (clean.includes("harold")) return "Harold";
  if (clean.includes("jonny") || clean.includes("jonaldinho")) return "Jonny";
  if (clean.startsWith("azlan")) return "Azlan";
  if (clean.startsWith("skan")) return "Skan";
  if (clean.startsWith("suribg") || clean.startsWith("suri")) return "Suri";
  if (clean.startsWith("lilly") || clean.startsWith("lily") || clean.startsWith("maple")) {
    return "Lilly";
  }
  if (clean.startsWith("annie")) return "Annie";
  if (clean === "son" || clean.startsWith("sonaka") || clean.startsWith("naka")) {
    return "Son";
  }

  return raw;
}

export function normalizeMatchResult(value: string): MatchResult {
  const norm = value.trim().toLowerCase();
  if (norm === "home win" || norm === "home") return "Home Win";
  if (norm === "away win" || norm === "away") return "Away Win";
  if (norm === "draw") return "Draw";
  if (norm === "win") return "Win";
  if (norm === "loss") return "Loss";
  throw new Error(`Invalid match result '${value}'. Must be Home Win, Away Win, or Draw.`);
}

export function parseTypedPlayerLines(
  text: string,
  sideLabel: "Home" | "Away"
): { candidates: PlayerCandidate[]; errors: string[] } {
  const candidates: PlayerCandidate[] = [];
  const errors: string[] = [];
  const lines = text
    .split(/\r?\n/)
    .map((l) => l.trim())
    .filter(Boolean);

  lines.forEach((line, idx) => {
    const parts = line.split(",").map((p) => p.trim());
    if (parts.length !== 3) {
      errors.push(
        `${sideLabel} line ${idx + 1} ('${line}'): expected 'Name, Goals, Assists'.`
      );
      return;
    }
    const [rawName, rawGoals, rawAssists] = parts;
    const player = canonicalizePlayerName(rawName);
    if (!player) {
      errors.push(`${sideLabel} line ${idx + 1}: player name cannot be empty.`);
      return;
    }
    const goals = Number(rawGoals);
    const assists = Number(rawAssists);
    if (!Number.isInteger(goals) || goals < 0 || !Number.isInteger(assists) || assists < 0) {
      errors.push(
        `${sideLabel} line ${idx + 1} ('${line}'): goals and assists must be non-negative integers.`
      );
      return;
    }
    candidates.push({ player, goals, assists });
  });

  return { candidates, errors };
}

export function buildMatchFromSides(params: {
  home: PlayerCandidate[];
  away: PlayerCandidate[];
  homeTeam?: string;
  awayTeam?: string;
  homeScore?: number;
  awayScore?: number;
  resultOverride?: MatchResult | null;
}) {
  const { home, away, resultOverride } = params;
  if (home.length < 2 || away.length < 2) {
    throw new Error(
      `Co-op matches require at least 2 players in both Home and Away teams (got ${home.length} Home vs ${away.length} Away).`
    );
  }
  if (home.length !== away.length) {
    throw new Error(
      `Home and Away teams must have an equal number of players (got ${home.length} Home vs ${away.length} Away).`
    );
  }

  const homeTeam =
    params.homeTeam?.trim() || home.map((p) => p.player).join(" & ");
  const awayTeam =
    params.awayTeam?.trim() || away.map((p) => p.player).join(" & ");
  const homeScore =
    params.homeScore !== undefined
      ? params.homeScore
      : home.reduce((s, p) => s + p.goals, 0);
  const awayScore =
    params.awayScore !== undefined
      ? params.awayScore
      : away.reduce((s, p) => s + p.goals, 0);

  let result: MatchResult;
  if (resultOverride) {
    result = resultOverride;
  } else if (homeScore > awayScore) {
    result = "Home Win";
  } else if (homeScore < awayScore) {
    result = "Away Win";
  } else {
    result = "Draw";
  }

  const hOutcome: MatchResult =
    result === "Home Win" || result === "Win"
      ? "Win"
      : result === "Away Win" || result === "Loss"
        ? "Loss"
        : "Draw";
  const aOutcome: MatchResult =
    result === "Away Win" || result === "Loss"
      ? "Win"
      : result === "Home Win" || result === "Win"
        ? "Loss"
        : "Draw";

  const player_stats: PlayerStat[] = [
    ...home.map((p) => ({
      player: canonicalizePlayerName(p.player),
      goals: p.goals,
      assists: p.assists,
      result: hOutcome,
    })),
    ...away.map((p) => ({
      player: canonicalizePlayerName(p.player),
      goals: p.goals,
      assists: p.assists,
      result: aOutcome,
    })),
  ];

  const notes = `Score: ${homeTeam} ${homeScore} - ${awayScore} ${awayTeam} (${result})`;

  return {
    homeTeam,
    awayTeam,
    homeScore,
    awayScore,
    result,
    notes,
    player_stats,
  };
}
