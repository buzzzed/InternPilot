// What the model's answer to one form question looks like (proof of concept, decision 087).
//
// It describes the same answer as the Pydantic model in agents/resolver.py, which stays the authority: every answer
// read here is validated by it afterwards. tests/test_baml_contracts.py fails if the two drift apart.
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
