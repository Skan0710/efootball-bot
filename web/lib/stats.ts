import {
  canonicalizePlayerName,
  MatchRecord,
  PlayerAggregateRecord,
  PlayerStat,
} from "./models";

export type LeaderboardCategory =
  | "Goals"
  | "Assists"
  | "G/A"
  | "Wins"
  | "Losses"
  | "Draws"
  | "Win Rate"
  | "Matches Played"
  | "GPG"
  | "APG"
  | "G/A Per Game"
  | "Hattricks"
  | "Clean Sheets";

export function extractMatchScores(match: MatchRecord): [number, number] {
  const m = match.notes.match(/(\d+)\s*-\s*(\d+)/);
  if (m) {
    return [Number(m[1]), Number(m[2])];
  }
  const wins = match.player_stats
    .filter((p) => p.result === "Win" || p.result === "Home Win")
    .reduce((s, p) => s + p.goals, 0);
  const losses = match.player_stats
    .filter((p) => p.result === "Loss" || p.result === "Away Win")
    .reduce((s, p) => s + p.goals, 0);
  return [wins, losses];
}

export function splitMatchSides(match: MatchRecord): {
  home: PlayerStat[];
  away: PlayerStat[];
} {
  const stats = match.player_stats || [];
  const n = stats.length;
  if (n >= 2 && n % 2 === 0) {
    return {
      home: stats.slice(0, n / 2),
      away: stats.slice(n / 2),
    };
  }
  const wins = stats.filter((p) => p.result === "Win" || p.result === "Home Win");
  const losses = stats.filter((p) => p.result === "Loss" || p.result === "Away Win");
  if (wins.length && losses.length) {
    if (match.result === "Away Win") return { home: losses, away: wins };
    return { home: wins, away: losses };
  }
  return { home: stats, away: [] };
}

export function calculatePlayerAggregates(
  matches: MatchRecord[]
): PlayerAggregateRecord[] {
  const map = new Map<
    string,
    {
      player: string;
      matches: number;
      goals: number;
      assists: number;
      wins: number;
      losses: number;
      draws: number;
      hattricks: number;
      cleanSheets: number;
    }
  >();

  for (const match of matches) {
    const [hScore, aScore] = extractMatchScores(match);
    const { home, away } = splitMatchSides(match);
    const homeKeys = new Set(home.map((p) => canonicalizePlayerName(p.player).toLowerCase()));

    for (const stat of match.player_stats || []) {
      const canonical = canonicalizePlayerName(stat.player);
      const key = canonical.toLowerCase();
      if (!key) continue;

      let entry = map.get(key);
      if (!entry) {
        entry = {
          player: canonical,
          matches: 0,
          goals: 0,
          assists: 0,
          wins: 0,
          losses: 0,
          draws: 0,
          hattricks: 0,
          cleanSheets: 0,
        };
        map.set(key, entry);
      }

      entry.matches += 1;
      entry.goals += stat.goals;
      entry.assists += stat.assists;
      if (stat.goals >= 3) entry.hattricks += 1;

      if (stat.result === "Win" || stat.result === "Home Win") entry.wins += 1;
      else if (stat.result === "Loss" || stat.result === "Away Win") entry.losses += 1;
      else if (stat.result === "Draw") entry.draws += 1;

      const isHome =
        homeKeys.has(key) ||
        (match.result === "Home Win" && (stat.result === "Win" || stat.result === "Home Win")) ||
        (match.result === "Away Win" && (stat.result === "Loss" || stat.result === "Away Win"));
      const conceded = isHome ? aScore : hScore;
      if (conceded === 0 && away.length > 0) {
        entry.cleanSheets += 1;
      }
    }
  }

  return Array.from(map.values()).map((d) => {
    const ga = d.goals + d.assists;
    const mp = d.matches;
    return {
      player: d.player,
      matches_played: mp,
      goals: d.goals,
      assists: d.assists,
      ga,
      wins: d.wins,
      losses: d.losses,
      draws: d.draws,
      win_rate: mp > 0 ? Number(((d.wins / mp) * 100).toFixed(1)) : 0,
      loss_rate: mp > 0 ? Number(((d.losses / mp) * 100).toFixed(1)) : 0,
      gpg: mp > 0 ? Number((d.goals / mp).toFixed(2)) : 0,
      apg: mp > 0 ? Number((d.assists / mp).toFixed(2)) : 0,
      gapg: mp > 0 ? Number((ga / mp).toFixed(2)) : 0,
      hattricks: d.hattricks,
      clean_sheets: d.cleanSheets,
    };
  });
}

export function sortLeaderboard(
  records: PlayerAggregateRecord[],
  category: LeaderboardCategory
): PlayerAggregateRecord[] {
  const copy = [...records];
  copy.sort((a, b) => {
    switch (category) {
      case "Goals":
        return b.goals - a.goals || b.assists - a.assists || b.win_rate - a.win_rate;
      case "Assists":
        return b.assists - a.assists || b.goals - a.goals || b.win_rate - a.win_rate;
      case "G/A":
        return b.ga - a.ga || b.goals - a.goals || b.assists - a.assists;
      case "Wins":
        return b.wins - a.wins || b.win_rate - a.win_rate || b.goals - a.goals;
      case "Losses":
        return b.losses - a.losses || b.loss_rate - a.loss_rate;
      case "Draws":
        return b.draws - a.draws || b.matches_played - a.matches_played;
      case "Win Rate":
        return b.win_rate - a.win_rate || b.wins - a.wins || b.matches_played - a.matches_played;
      case "Matches Played":
        return b.matches_played - a.matches_played || b.wins - a.wins || b.goals - a.goals;
      case "GPG":
        return b.gpg - a.gpg || b.goals - a.goals;
      case "APG":
        return b.apg - a.apg || b.assists - a.assists;
      case "G/A Per Game":
        return b.gapg - a.gapg || b.ga - a.ga;
      case "Hattricks":
        return b.hattricks - a.hattricks || b.goals - a.goals;
      case "Clean Sheets":
        return b.clean_sheets - a.clean_sheets || b.wins - a.wins;
      default:
        return b.goals - a.goals;
    }
  });
  return copy;
}

export function calculateModeLeaderboard(
  matches: MatchRecord[],
  mode: "2v2" | "3v3",
  category: LeaderboardCategory
): PlayerAggregateRecord[] {
  const expectedCount = mode === "2v2" ? 4 : 6;
  const filtered = matches.filter((m) => {
    const { home, away } = splitMatchSides(m);
    const sideLen = expectedCount / 2;
    return home.length === sideLen && away.length === sideLen;
  });
  return sortLeaderboard(calculatePlayerAggregates(filtered), category);
}

export interface TeamLeaderRecord {
  leader: string;
  wins: number;
  matches_led: number;
  losses: number;
  draws: number;
  win_rate: number;
}

export function calculateTeamLeaders(matches: MatchRecord[]): TeamLeaderRecord[] {
  const leaders = new Map<
    string,
    { leader: string; wins: number; matches_led: number; losses: number; draws: number }
  >();

  for (const match of matches) {
    if (match.played_at < "2026-11-18") continue;
    const { home, away } = splitMatchSides(match);
    const caps = [home[0], away[0]].filter((c): c is PlayerStat => Boolean(c));
    for (const cap of caps) {
      const name = canonicalizePlayerName(cap.player);
      const key = name.toLowerCase();
      let rec = leaders.get(key);
      if (!rec) {
        rec = { leader: name, wins: 0, matches_led: 0, losses: 0, draws: 0 };
        leaders.set(key, rec);
      }
      rec.matches_led += 1;
      if (cap.result === "Win" || cap.result === "Home Win") rec.wins += 1;
      else if (cap.result === "Loss" || cap.result === "Away Win") rec.losses += 1;
      else rec.draws += 1;
    }
  }

  return Array.from(leaders.values())
    .map((r) => ({
      ...r,
      win_rate: r.matches_led > 0 ? Number(((r.wins / r.matches_led) * 100).toFixed(1)) : 0,
    }))
    .sort((a, b) => b.wins - a.wins || b.win_rate - a.win_rate || b.matches_led - a.matches_led);
}

export interface PlayerCardStats {
  player: string;
  ovr: number;
  position: string;
  pac: number;
  sho: number;
  pas: number;
  dri: number;
  def: number;
  phy: number;
  matches: number;
  goals: number;
  assists: number;
  win_rate: number;
}

export function calculatePlayerCardStats(
  record: PlayerAggregateRecord
): PlayerCardStats {
  const mp = Math.max(1, record.matches_played);
  const clamp = (v: number) => Math.max(55, Math.min(99, Math.round(v)));

  const sho = clamp(64 + record.gpg * 18 + Math.min(record.hattricks, 5) * 1.5);
  const pas = clamp(64 + record.apg * 22 + record.win_rate * 0.08);
  const dri = clamp(65 + record.gapg * 11 + record.gpg * 4);
  const pac = clamp(66 + record.gapg * 10 + record.win_rate * 0.1);
  const def = clamp(60 + (record.clean_sheets / mp) * 28 + record.win_rate * 0.14);
  const phy = clamp(63 + Math.min(record.matches_played, 40) * 0.35 + record.win_rate * 0.12);

  let position = "CM";
  if (record.player.toLowerCase() === "harold") position = "GK";
  else if (record.gpg >= record.apg * 1.35 && record.gpg >= 0.9) position = "ST";
  else if (record.apg > record.gpg * 1.2) position = "CAM";
  else if (def >= sho + 4) position = "CB";

  const ovr = clamp((pac + sho + pas + dri + def + phy) / 6 + (record.win_rate >= 55 ? 2 : 0));

  return {
    player: record.player,
    ovr,
    position,
    pac,
    sho,
    pas,
    dri,
    def,
    phy,
    matches: record.matches_played,
    goals: record.goals,
    assists: record.assists,
    win_rate: record.win_rate,
  };
}

export function getMatchMotm(match: MatchRecord): PlayerStat | null {
  if (!match.player_stats?.length) return null;
  const sorted = [...match.player_stats].sort((a, b) => {
    const scoreA = a.goals * 2 + a.assists * 1.5 + (a.result === "Win" ? 1 : 0);
    const scoreB = b.goals * 2 + b.assists * 1.5 + (b.result === "Win" ? 1 : 0);
    return scoreB - scoreA || b.goals - a.goals || b.assists - a.assists;
  });
  return sorted[0];
}
