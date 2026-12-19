import { NextRequest, NextResponse } from "next/server";
import { canonicalizePlayerName, MatchRecord } from "@/lib/models";
import {
  calculateModeLeaderboard,
  calculatePlayerAggregates,
  calculateTeamLeaders,
  sortLeaderboard,
} from "@/lib/stats";
import { supabaseRest } from "@/lib/supabase";

function buildStatsContext(matches: MatchRecord[]): string {
  const aggs = sortLeaderboard(calculatePlayerAggregates(matches), "Goals");
  const lb2v2 = calculateModeLeaderboard(matches, "2v2", "Wins");
  const lb3v3 = calculateModeLeaderboard(matches, "3v3", "Wins");
  const captains = calculateTeamLeaders(matches);

  const lines: string[] = [];
  lines.push(`TOTAL MATCHES: ${matches.length}`);
  lines.push("\nOVERALL PLAYER STATS:");
  for (const r of aggs) {
    lines.push(
      `- ${r.player}: MP=${r.matches_played}, W=${r.wins}, L=${r.losses}, D=${r.draws}, WR=${r.win_rate}%, G=${r.goals}, A=${r.assists}, GA=${r.ga}, GPG=${r.gpg}, APG=${r.apg}, Hattricks=${r.hattricks}, CS=${r.clean_sheets}`
    );
  }

  lines.push("\n2v2 STATS:");
  for (const r of lb2v2) {
    lines.push(`- ${r.player}: MP=${r.matches_played}, W=${r.wins}, WR=${r.win_rate}%, G=${r.goals}, A=${r.assists}`);
  }

  lines.push("\n3v3 STATS:");
  for (const r of lb3v3) {
    lines.push(`- ${r.player}: MP=${r.matches_played}, W=${r.wins}, WR=${r.win_rate}%, G=${r.goals}, A=${r.assists}`);
  }

  lines.push("\nCAPTAINS (TEAM LEADERS):");
  for (const c of captains) {
    lines.push(`- ${c.leader}: Led=${c.matches_led}, W=${c.wins}, L=${c.losses}, WR=${c.win_rate}%`);
  }

  lines.push("\nRECENT 20 MATCHES (newest first):");
  for (const m of matches.slice(0, 20)) {
    const pStr = (m.player_stats || [])
      .map((p) => `${canonicalizePlayerName(p.player)}(${p.goals}G/${p.assists}A/${p.result})`)
      .join(", ");
    lines.push(`- ${m.match_id} | ${m.played_at} | ${m.notes} | [${pStr}]`);
  }

  return lines.join("\n");
}

function stripReasoning(text: string): string {
  return text.replace(/<think>[\s\S]*?<\/think>/gi, "").trim();
}

export async function POST(req: NextRequest) {
  try {
    const body = (await req.json()) as {
      question?: string;
    };

    const question = (body.question || "").trim();
    if (question.length < 3 || question.length > 300) {
      return NextResponse.json(
        { error: "Question must be between 3 and 300 characters." },
        { status: 400 }
      );
    }

    const keys = [
      process.env.GROQ_API_KEY?.trim(),
      process.env.GROQ_API_KEY_SECONDARY?.trim(),
      process.env.GROQ_API_KEY_BACKUP?.trim(),
    ].filter((k): k is string => Boolean(k));

    if (keys.length === 0) {
      return NextResponse.json(
        { error: "GROQ_API_KEY is not configured." },
        { status: 500 }
      );
    }

    const matches = await supabaseRest<MatchRecord[]>(
      "matches?select=match_id,played_at,result,submitted_by,screenshot_ref,notes,player_stats&order=played_at.desc"
    );

    if (!matches || matches.length === 0) {
      return NextResponse.json({
        answer: "No matches recorded yet, so there is nothing to answer from.",
        matchCount: 0,
      });
    }

    const system =
      "You answer questions about a group of friends' eFootball co-op match stats. " +
      "Use only the data provided. If the data can't answer the question, say so in one sentence. " +
      "Never invent numbers. Keep answers under 120 words, friendly, and plain text with at most a short list. " +
      "The person asking is anonymous; if the question says 'I' or 'me', ask them to name their player.";

    const context = buildStatsContext(matches);
    const model = (process.env.GROQ_CHAT_MODEL || "llama-3.3-70b-versatile").trim();

    let answer: string | null = null;
    let lastError = "Failed to get AI response";

    for (const key of keys) {
      try {
        const res = await fetch("https://api.groq.com/openai/v1/chat/completions", {
          method: "POST",
          headers: {
            Authorization: `Bearer ${key}`,
            "Content-Type": "application/json",
          },
          body: JSON.stringify({
            model,
            messages: [
              { role: "system", content: system },
              { role: "user", content: `DATA\n${context}\n\nQUESTION\n${question}` },
            ],
            temperature: 0.2,
            max_tokens: 450,
          }),
        });

        if (!res.ok) {
          lastError = `Groq HTTP ${res.status}`;
          continue;
        }
        const data = await res.json();
        const raw = data?.choices?.[0]?.message?.content;
        if (raw) {
          answer = stripReasoning(String(raw)).slice(0, 1800);
          break;
        }
      } catch (err) {
        lastError = err instanceof Error ? err.message : String(err);
      }
    }

    if (!answer) {
      return NextResponse.json({ error: lastError }, { status: 502 });
    }

    return NextResponse.json({
      answer,
      matchCount: matches.length,
    });
  } catch (err) {
    const msg = err instanceof Error ? err.message : "Failed to answer question";
    return NextResponse.json({ error: msg }, { status: 500 });
  }
}
