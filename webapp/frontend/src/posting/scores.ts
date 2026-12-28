/** Whether a score passes: judged as given, never as shown. */
export function passes(score: number, threshold: number): boolean {
  return score >= threshold
}

/** A score, to two decimals, or to as many as it takes not to look on the other side of the
 * threshold it is shown beside: 0.4996 never reads as 0.50 beside 0.50. */
export function scoreText(score: number, threshold?: number): string {
  for (let digits = 2; digits <= 20; digits += 1) {
    const text = score.toFixed(digits)
    if (threshold === undefined || passes(Number(text), threshold) === passes(score, threshold)) {
      return text
    }
  }
  return String(score)
}

/** A threshold, to two decimals or as many more as the user gave it. */
export function needsText(threshold: number): string {
  const text = threshold.toFixed(2)
  return Number(text) === threshold ? text : String(threshold)
}
