// Lenient, meaning-first grading for open answers (runs in the browser, no API).
// Verdicts: "correct" ✅ · "fixes" 🟡 (correct, with small fixes) · "wrong" ❌
(function (root) {
  const stripAccents = s => s.normalize('NFD').replace(/[̀-ͯ]/g, '');
  const norm = s => stripAccents(String(s).toLowerCase()).replace(/[^a-z0-9\s]/g, ' ').replace(/\s+/g, ' ').trim();
  const words = s => String(s).toLowerCase().match(/[\p{L}\p{N}]+/gu) || [];

  function lev(a, b) {
    if (a === b) return 0;
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
      const cur = [i];
      for (let j = 1; j <= b.length; j++)
        cur[j] = Math.min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = cur;
    }
    return prev[b.length];
  }
  // Typos allowed: 1 edit on words of 4+ letters, 2 edits on words of 7+ letters. Accents never count.
  function fuzzyEq(a, b) {
    a = norm(a); b = norm(b);
    if (a === b) return true;
    const n = Math.max(a.length, b.length), d = lev(a, b);
    return (n >= 4 && d <= 1) || (n >= 7 && d <= 2);
  }

  function hasKeyword(answer, kw) {
    const A = norm(answer), K = norm(kw);
    if (!K) return false;
    if (K.includes(' ')) return (' ' + A + ' ').includes(' ' + K + ' ');
    return A.split(' ').some(t => fuzzyEq(t, K));
  }

  // How much of a model answer's content shows up in the learner's answer (0..1).
  function similarity(answer, model) {
    const mw = words(model).filter(w => w.length > 2), aw = words(answer);
    if (!mw.length) return 0;
    return mw.filter(m => aw.some(a => fuzzyEq(a, m))).length / mw.length;
  }

  // Word-level corrections against a vocabulary of known-good words.
  function corrections(answer, vocab) {
    const exact = new Set(vocab.map(w => w.toLowerCase()));
    const out = [];
    for (const w of words(answer)) {
      if (exact.has(w) || w.length < 3) continue;
      let best = null, bestD = 9;
      for (const v of exact) {
        if (!fuzzyEq(w, v)) continue;
        const d = lev(w, v);
        if (d < bestD) { best = v; bestD = d; }
      }
      if (best && !out.some(c => c.wrong === w)) {
        const a = stripAccents(w), b = stripAccents(best);
        const stem = x => x.replace(/[aeiou]?[ms]?$/, '');
        const reason = a === b ? 'accent'
          : stem(a) === stem(b) ? 'word ending (gender / plural / verb form)' : 'spelling';
        out.push({ wrong: w, right: best, reason });
      }
    }
    return out;
  }

  // Pick the language the learner wrote in: the vocabulary with more exact hits wins.
  function pickVocab(answer, ptVocab, enVocab) {
    const aw = words(answer);
    const hits = v => { const s = new Set(v.map(x => x.toLowerCase())); return aw.filter(w => s.has(w)).length; };
    return hits(enVocab) > hits(ptVocab) ? { lang: 'en', vocab: enVocab } : { lang: 'pt', vocab: ptVocab };
  }

  function gradeOpen(answer, q, ptVocab, enVocab) {
    const ideas = q.key_ideas || [];
    const hit = ideas.filter(i => i.keywords.some(k => hasKeyword(answer, k)));
    const missing = ideas.filter(i => !hit.includes(i));
    const models = [...(q.model_answers_pt || []), ...(q.model_answers_en || [])];
    const best = models.map(m => ({ m, s: similarity(answer, m) })).sort((a, b) => b.s - a.s)[0] || { m: '', s: 0 };
    const coverage = ideas.length ? hit.length / ideas.length : best.s;
    const { lang, vocab } = pickVocab(answer, ptVocab, enVocab);
    const fixes = lang === 'pt' ? corrections(answer, vocab) : [];

    let verdict;
    if (coverage >= 1 || best.s >= 0.8) verdict = fixes.length ? 'fixes' : 'correct';
    else if (coverage >= 0.5 || best.s >= 0.5) verdict = 'fixes';
    else verdict = 'wrong';
    return { verdict, fixes, missing: verdict === 'correct' ? [] : missing.map(i => i.idea), closest: best.m, lang };
  }

  function gradeFree(answer, ptVocab) {
    const fixes = corrections(answer, ptVocab);
    return { verdict: fixes.length ? 'fixes' : 'correct', fixes, missing: [] };
  }

  const api = { norm, stripAccents, lev, fuzzyEq, similarity, corrections, gradeOpen, gradeFree, words };
  if (typeof module !== 'undefined') module.exports = api; else root.Grader = api;
})(this);
