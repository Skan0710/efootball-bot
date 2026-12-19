import { canonicalizePlayerName, PlayerCandidate } from "./models";

export interface VisionOCRResponse {
  team: string;
  candidates: PlayerCandidate[];
  totalGoals: number;
}

const PROMPT = `You are an expert eFootball / PES post-match statistics extraction assistant.
Analyze the provided screenshot of the eFootball post-match 'Match Details' screen.

Task instructions:
1. Identify the team name or abbreviation shown on the top-left (e.g. 'JFC', 'MUN', 'FCB').
2. Identify all player usernames displayed in columns across the top header row strictly in LEFT-TO-RIGHT order (e.g. 'itsJonaldinhoH', 'SkanRocky', 'MrAshy21', 'yeehawww_10'). The FIRST (leftmost) player in that top row is the Team Leader, followed by the 2nd and 3rd teammates. There are typically 2 or 3 co-op players.
3. For each player column, find their exact numerical stats in the table rows:
   - 'Goals': Look at the row labeled 'Goals' and read the integer under each player's column.
   - 'Assist' / 'Assists': Look at the row labeled 'Assist' and read the integer under each player's column.

Respond ONLY with valid JSON following this exact schema:
{
  "team": "<team_name>",
  "players": [
    {"player": "<exact username>", "goals": <int>, "assists": <int>}
  ]
}
Do not include any Markdown explanation or commentary. Output valid JSON only.`;

export async function extractStatsFromBase64Image(
  dataUrl: string
): Promise<VisionOCRResponse> {
  const keys = [
    process.env.GROQ_API_KEY?.trim(),
    process.env.GROQ_API_KEY_SECONDARY?.trim(),
    process.env.GROQ_API_KEY_BACKUP?.trim(),
  ].filter((k): k is string => Boolean(k));

  if (keys.length === 0) {
    throw new Error("GROQ_API_KEY is not configured in environment variables.");
  }

  const model = (process.env.GROQ_VISION_MODEL || "qwen/qwen3.8-27b").trim();
  let lastError = "Unknown OCR error";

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
            {
              role: "user",
              content: [
                { type: "text", text: PROMPT },
                { type: "image_url", image_url: { url: dataUrl } },
              ],
            },
          ],
          temperature: 0.1,
          max_tokens: 1000,
          response_format: { type: "json_object" },
        }),
      });

      if (!res.ok) {
        lastError = `Groq HTTP ${res.status}: ${(await res.text()).slice(0, 200)}`;
        continue;
      }

      const data = await res.json();
      const content = data?.choices?.[0]?.message?.content;
      if (!content) {
        lastError = "Empty response from Groq Vision API";
        continue;
      }

      const parsed = JSON.parse(content) as {
        team?: string;
        players?: Array<{ player?: string; goals?: number; assists?: number }>;
      };
      const players = (parsed.players || [])
        .map((p) => ({
          player: canonicalizePlayerName(String(p.player || "").trim()),
          goals: Math.max(0, Math.floor(Number(p.goals || 0))),
          assists: Math.max(0, Math.floor(Number(p.assists || 0))),
        }))
        .filter((p) => Boolean(p.player));

      return {
        team: String(parsed.team || "Team").trim(),
        candidates: players,
        totalGoals: players.reduce((s, p) => s + p.goals, 0),
      };
    } catch (err) {
      lastError = err instanceof Error ? err.message : String(err);
    }
  }

  throw new Error(`OCR failed across all keys: ${lastError}`);
}
