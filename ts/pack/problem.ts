/** Something that whoever builds can put right. main.ts says it in one line, without a trace. */
export class Problem extends Error {
  override readonly name = "Problem";
}
