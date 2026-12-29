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

const LOSS_EXEMPT_MATCH_IDS = new Set(["M-20261229-DBAA5D"]);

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
      if (
        LOSS_EXEMPT_MATCH_IDS.has(match.match_id) &&
        (stat.result === "Loss" || stat.result === "Away Win")
      ) {
        continue;
      }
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

export function calculatePlayerConcededAndCleanSheets(
  matches: MatchRecord[]
): Map<string, { goals_conceded: number; clean_sheets: number; matches: number }> {
  const csMap = new Map<
    string,
    { goals_conceded: number; clean_sheets: number; matches: number }
  >();

  for (const match of matches) {
    const [hScore, aScore] = extractMatchScores(match);
    const { home, away } = splitMatchSides(match);
    const homeKeys = new Set(
      home.map((p) => canonicalizePlayerName(p.player).toLowerCase())
    );

    for (const stat of match.player_stats || []) {
      if (
        LOSS_EXEMPT_MATCH_IDS.has(match.match_id) &&
        (stat.result === "Loss" || stat.result === "Away Win")
      ) {
        continue;
      }
      const key = canonicalizePlayerName(stat.player).toLowerCase();
      if (!key) continue;

      let entry = csMap.get(key);
      if (!entry) {
        entry = { goals_conceded: 0, clean_sheets: 0, matches: 0 };
        csMap.set(key, entry);
      }

      const isHome =
        homeKeys.has(key) ||
        (match.result === "Home Win" &&
          (stat.result === "Win" || stat.result === "Home Win")) ||
        (match.result === "Away Win" &&
          (stat.result === "Loss" || stat.result === "Away Win"));

      const conceded = isHome ? aScore : hScore;
      entry.matches += 1;
      entry.goals_conceded += conceded;
      if (conceded === 0 && away.length > 0) {
        entry.clean_sheets += 1;
      }
    }
  }

  return csMap;
}

function assignIndividualPosition(
  canonical: string,
  pace: number,
  shooting: number,
  passing: number,
  dribbling: number,
  defending: number,
  physical: number
): string {
  const key = canonical.trim().toLowerCase();
  if (key === "harold") return "GK";

  const statsList = [pace, shooting, passing, dribbling, defending, physical];
  if (statsList.every((s) => s >= 80)) {
    if (shooting === Math.max(...statsList) && shooting >= passing + 8) {
      return "ST";
    }
    return "CM";
  }

  const isMidfield = passing >= shooting && passing >= defending;
  const isDefence = defending >= shooting && defending >= passing;
  const isAttack = !isMidfield && !isDefence;

  if (pace >= 75 && dribbling >= 75) {
    if (defending >= 75 && isDefence) return "LB";
    if (shooting >= 75 && isAttack) return "LW";
  }

  const is4Stat =
    (pace >= 75 &&
      dribbling >= 75 &&
      passing >= 75 &&
      (shooting >= 75 || defending >= 75)) ||
    (isMidfield &&
      pace >= 75 &&
      dribbling >= 75 &&
      (shooting >= 75 || defending >= 75));
  if (is4Stat) {
    return shooting >= defending ? "CAM" : "CDM";
  }

  if (isDefence) return "CB";
  if (isMidfield) return "CM";
  return "ST";
}

function computePlayerDefendingStat(
  canonical: string,
  record: PlayerAggregateRecord,
  matches: MatchRecord[],
  allRecords: PlayerAggregateRecord[],
  csMap: Map<string, { goals_conceded: number; clean_sheets: number; matches: number }>
): number {
  const key = canonical.trim().toLowerCase();
  if (key === "harold") return 99;

  const cEntry = csMap.get(key);
  const goalsConceded = cEntry?.goals_conceded ?? 0;
  const cleanSheets = Math.max(record.clean_sheets, cEntry?.clean_sheets ?? 0);
  const mp = record.matches_played;
  const wins = record.wins;
  const winRate = record.win_rate;

  const cMatches = cEntry?.matches || Math.max(mp, 1);
  const gcPerGame = goalsConceded / cMatches;
  const csRate = cleanSheets / Math.max(mp, 1);
  const winFactor = Math.max(
    0,
    Math.min(1, mp > 0 ? wins / Math.max(mp, 1) : winRate / 100.0)
  );

  const gcCal = Math.max(0, Math.min(1, (3.5 - gcPerGame) / 2.5));
  const csCal = Math.max(0, Math.min(1, csRate / 0.25));
  const score1 = 0.5 * gcCal + 0.3 * csCal + 0.2 * winFactor;

  let score2 = score1;
  const benchPlayers: Array<{ gc_pg: number; cs_rate: number }> = [];
  for (const r of allRecords) {
    const pKey = canonicalizePlayerName(r.player).trim().toLowerCase();
    if (pKey === "harold" || r.matches_played < 3) continue;
    const pCEntry = csMap.get(pKey);
    const pGc = pCEntry?.goals_conceded ?? 0;
    const pCs = Math.max(r.clean_sheets, pCEntry?.clean_sheets ?? 0);
    const pCm = pCEntry?.matches || Math.max(r.matches_played, 1);
    benchPlayers.push({
      gc_pg: pGc / pCm,
      cs_rate: pCs / Math.max(r.matches_played, 1),
    });
  }

  if (benchPlayers.length > 0) {
    const minGc = Math.min(...benchPlayers.map((p) => p.gc_pg));
    const maxGc = Math.max(...benchPlayers.map((p) => p.gc_pg));
    const minCs = Math.min(...benchPlayers.map((p) => p.cs_rate));
    const maxCs = Math.max(...benchPlayers.map((p) => p.cs_rate));

    const gcRel =
      maxGc > minGc ? Math.max(0, Math.min(1, (maxGc - gcPerGame) / (maxGc - minGc))) : 0.5;
    const csRel =
      maxCs > minCs ? Math.max(0, Math.min(1, (csRate - minCs) / (maxCs - minCs))) : 0.5;
    score2 = 0.5 * gcRel + 0.35 * csRel + 0.15 * winFactor;
  }

  const rawDef = 0.5 * score1 + 0.5 * score2;
  const defDampingK = 3.0;
  const baselineDef = 0.45;
  const dampedDef =
    (mp / (mp + defDampingK)) * rawDef +
    (defDampingK / (mp + defDampingK)) * baselineDef;
  let defending = Math.max(60, Math.min(99, Math.round(60.0 + 39.0 * dampedDef)));
  if (mp >= 5) {
    defending = Math.max(defending, 68);
  }
  return defending;
}

const CARD_EXCLUDED_MATCH_IDS = new Set(["M-20261229-DBAA5D"]);

export function calculatePlayerCardStats(
  record: PlayerAggregateRecord,
  allRecords: PlayerAggregateRecord[] = [],
  matches: MatchRecord[] = []
): PlayerCardStats {
  const canonical = canonicalizePlayerName(record.player);
  const key = canonical.trim().toLowerCase();

  if (key === "harold") {
    return {
      player: "Harold",
      ovr: 99,
      position: "GK",
      pac: 99,
      sho: 99,
      pas: 99,
      dri: 99,
      def: 99,
      phy: 99,
      matches: 99,
      goals: 0,
      assists: 0,
      win_rate: 100,
    };
  }

  const cardMatches = matches.filter((m) => !CARD_EXCLUDED_MATCH_IDS.has(m.match_id));
  let cardRecords = allRecords.length > 0 ? allRecords : [record];
  let cardRecord = record;
  if (cardMatches.length !== matches.length && cardMatches.length > 0) {
    cardRecords = calculatePlayerAggregates(cardMatches);
    cardRecord =
      cardRecords.find(
        (r) => canonicalizePlayerName(r.player).trim().toLowerCase() === key
      ) || record;
  }

  const mp = cardRecord.matches_played;
  const goals = cardRecord.goals;
  const assists = cardRecord.assists;
  const gpg = cardRecord.gpg;
  const apg = cardRecord.apg;
  const gapg = cardRecord.gapg;
  const winRate = cardRecord.win_rate;

  const clamp60 = (v: number) => Math.max(60, Math.min(99, Math.round(v)));

  const pace = clamp60(73.0 + gapg * 6.5 + (winRate / 100.0) * 10.0);
  const shooting = clamp60(64.0 + Math.min(goals * 0.36, 18.0) + gpg * 8.5);
  const passing = clamp60(65.0 + Math.min(assists * 0.46, 16.0) + apg * 11.0);
  const dualThreat = Math.min(gpg, 1.0) * Math.min(apg, 0.8) * 6.0;
  const dribbling = clamp60(68.0 + gapg * 7.0 + dualThreat);

  const csMap = calculatePlayerConcededAndCleanSheets(cardMatches);
  const defending = computePlayerDefendingStat(
    canonical,
    cardRecord,
    cardMatches,
    cardRecords,
    csMap
  );

  const stamina = Math.min(mp / 30.0, 1.0) * 8.0;
  const defResilience = defending >= 75 ? 7.0 : 4.0;
  const physical = clamp60(68.0 + stamina + defResilience + (winRate / 100.0) * 6.0);

  // Dynamic Dual-Anchor OVR: 50% Top-3 Mean + 50% All-6 Mean with Rookie Confidence Shield (mp < 5)
  const sSorted = [pace, shooting, passing, dribbling, defending, physical].sort(
    (a, b) => b - a
  );
  const top3Mean = (sSorted[0] + sSorted[1] + sSorted[2]) / 3.0;
  const all6Mean = sSorted.reduce((s, v) => s + v, 0) / 6.0;
  const rawOvr = 0.5 * top3Mean + 0.5 * all6Mean;

  let ovr = 60;
  if (mp > 0) {
    if (mp < 5) {
      const dampingK = 1.5;
      const squadBaseline = 75.0;
      const weightedOvr =
        (mp / (mp + dampingK)) * rawOvr + (dampingK / (mp + dampingK)) * squadBaseline;
      ovr = clamp60(weightedOvr);
    } else {
      ovr = clamp60(rawOvr);
    }
  }

  const position = assignIndividualPosition(
    canonical,
    pace,
    shooting,
    passing,
    dribbling,
    defending,
    physical
  );

  return {
    player: record.player,
    ovr,
    position,
    pac: pace,
    sho: shooting,
    pas: passing,
    dri: dribbling,
    def: defending,
    phy: physical,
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
