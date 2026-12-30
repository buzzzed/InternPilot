// What a structured answer looks like, for the three model tasks on the application path.
//
// These types describe the same answers as the Pydantic models in the agents, which stay the authority: every
// answer read here is validated by them afterwards. tests/test_baml_contracts.py fails if the two drift apart.
// BAML never sends a request from this project. internpilot/inference/baml_contracts.py only renders
// ctx.output_format and reads text, and the client below points nowhere on purpose.

client<llm> RouterOnly {
  provider openai-generic
  options {
    base_url "http://127.0.0.1:9/internpilot-router-only"
    model "none"
    api_key "unused"
  }
}

// How one form field is answered (agents/resolver.py, Resolved).
class Resolved {
  decision "answer" | "leave_blank" | "needs_human"
  answer string? @description("The answer text, or the exact option text for a single-choice field")
  selections string[] @description("Exact option texts for a multi-select field")
  fact_ids string[] @description("Ids like F3 or V2 of the facts relied on")
  why string? @description("One short sentence explaining the inference")
}

function ResolveField(instructions: string) -> Resolved {
  client RouterOnly
  prompt #"{{ instructions }}{{ ctx.output_format }}"#
}

// A written answer, sentence by sentence with the accomplishments and facts each one relies on
// (agents/writing/pipeline.py, EssayOut). The evidence ids are the model's selection of accomplishments.
class SentenceOut {
  text string @description("One sentence (or one bullet, without the leading '- ')")
  evidence string[] @description("Ids (E#, P#) this sentence relies on; empty only for a sentence that states no fact about the candidate")
}

class EssayOut {
  decision "answer" | "needs_person"
  sentences SentenceOut[]
  why string? @description("For needs_person: what fact is missing, in a short phrase")
}

function WriteEssay(instructions: string) -> EssayOut {
  client RouterOnly
  prompt #"{{ instructions }}{{ ctx.output_format }}"#
}

// What an employer works on, in its own words (agents/writing/company.py, BriefOut).
class BriefOut {
  priorities string[] @description("3-6 short phrases copied from the text: what this team builds or the problems it works on")
  mission string? @description("One phrase copied from the text naming what the company makes or does")
}

function ReadEmployer(instructions: string) -> BriefOut {
  client RouterOnly
  prompt #"{{ instructions }}{{ ctx.output_format }}"#
}
