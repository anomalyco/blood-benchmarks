#[cfg(test)]
mod footnotes;

#[derive(Clone, Copy, Debug, Eq, PartialEq)]
pub enum HeadVowelEligibility {
    Eligible,
    UnvocalizedHead,
    NonHebrew,
}

const HEAD_WORD_LIMIT: usize = 2;

fn is_hebrew_letter(c: char) -> bool {
    matches!(c, '\u{05d0}'..='\u{05ea}' | '\u{05f0}'..='\u{05f2}')
}

fn is_hebrew_mark(c: char) -> bool {
    matches!(c, '\u{0591}'..='\u{05bd}' | '\u{05bf}'..='\u{05c2}' | '\u{05c4}'..='\u{05c5}' | '\u{05c7}')
}

fn is_vowel_mark(c: char) -> bool {
    matches!(c, '\u{05b0}'..='\u{05bb}' | '\u{05c7}')
}

fn is_ignored_inside_word(c: char) -> bool {
    c.is_ascii_digit()
        || matches!(
            c,
            '\u{05f3}' | '\u{05f4}' | '⁰' | '¹' | '²' | '³' | '⁴' | '⁵' | '⁶' | '⁷' | '⁸' | '⁹'
        )
}

/// Classify the configured number of leading Hebrew lexical words in visible text.
pub fn head_vowel_eligibility(text: &str) -> HeadVowelEligibility {
    let mut word_count = 0;
    let mut any_vowel = false;
    let mut in_word = false;
    let mut word_has_vowel = false;
    let mut previous_was_waw = false;

    for c in text.chars() {
        if is_hebrew_letter(c) {
            in_word = true;
            previous_was_waw = c == 'ו';
        } else if is_hebrew_mark(c) {
            if in_word {
                if is_vowel_mark(c) || (c == '\u{05bc}' && previous_was_waw) {
                    word_has_vowel = true;
                }
                previous_was_waw = false;
            }
        } else if is_ignored_inside_word(c) {
            // Footnote digits and abbreviation marks do not split a Hebrew word.
        } else {
            if in_word && word_count < HEAD_WORD_LIMIT {
                any_vowel |= word_has_vowel;
                word_count += 1;
            }
            in_word = false;
            word_has_vowel = false;
            previous_was_waw = false;
            if word_count >= HEAD_WORD_LIMIT {
                break;
            }
        }
    }

    if in_word && word_count < HEAD_WORD_LIMIT {
        any_vowel |= word_has_vowel;
        word_count += 1;
    }

    if word_count == 0 {
        HeadVowelEligibility::NonHebrew
    } else if any_vowel {
        HeadVowelEligibility::Eligible
    } else {
        HeadVowelEligibility::UnvocalizedHead
    }
}

/// Return whether at least 80% of a nonempty word set has vowel marks.
pub fn enough_vowels(vowelled: u32, total: u32) -> bool {
    total > 0 && u64::from(vowelled) * 5 >= u64::from(total) * 4
}

fn is_reader_whitespace(c: char) -> bool {
    matches!(c, '\u{0009}'..='\u{000d}' | ' ' | '\u{00a0}' | '\u{1680}'
        | '\u{2000}'..='\u{200a}' | '\u{2028}' | '\u{2029}' | '\u{202f}'
        | '\u{205f}' | '\u{3000}' | '\u{feff}')
}

/// Split visible text into the Reader's whitespace and maqaf-delimited pieces.
pub fn words(input: &str) -> Vec<&str> {
    let mut result = Vec::new();
    let mut start = 0;
    while start < input.len() {
        let remaining = &input[start..];
        let run_end = remaining
            .char_indices()
            .find(|(_, character)| is_reader_whitespace(*character))
            .map_or(remaining.len(), |(position, _)| position);
        let run = &remaining[..run_end];
        let maqafs: Vec<usize> = run
            .match_indices('־')
            .map(|(position, _)| position)
            .collect();
        let end = if maqafs.len() >= 2 {
            maqafs[maqafs.len() - 2] + '־'.len_utf8()
        } else if let Some(position) = maqafs.last() {
            position + '־'.len_utf8()
        } else if let Some(position) = run.rfind('-') {
            position + 1
        } else {
            remaining[run_end..]
                .char_indices()
                .find(|(_, character)| !is_reader_whitespace(*character))
                .map_or(remaining.len(), |(position, _)| run_end + position)
        };
        result.push(&remaining[..end]);
        start += end;
    }
    result
}

fn is_latin_letter(c: char) -> bool {
    c.is_ascii_alphabetic() || matches!(c, '\u{00c0}'..='\u{024f}' | '\u{1e00}'..='\u{1eff}')
}

fn is_default_vowel(c: char) -> bool {
    let lowercase: String = c.to_lowercase().collect();
    matches!(
        lowercase.as_str(),
        "a" | "e" | "i" | "o" | "u" | "ā" | "ē" | "ī" | "ō" | "ū"
    )
}

/// Apply the Reader's default transliteration markers and apostrophe cleanup.
pub fn cleanup_default(input: &str) -> String {
    let rules = [
        ("%%%e", "e"),
        ("%%%a", "a"),
        ("%%%o", "o"),
        ("%%%i", "i"),
        ("%%%L", "ē"),
        ("%%%ō", "ō"),
        ("%%%u", "u"),
        ("$$$", "tz"),
        ("Q", "sh"),
        ("X", "adōnoi"),
    ];
    let mut output = input.to_owned();
    for (find, replacement) in rules {
        if output.contains(find) {
            output = output.replace(find, replacement);
        }
    }

    let mut chars = output.chars().peekable();
    let mut cleaned = String::with_capacity(output.len());
    while let Some(c) = chars.next() {
        if c == '\'' {
            let remove = chars
                .peek()
                .copied()
                .is_some_and(|next| is_latin_letter(next) && !is_default_vowel(next));
            if !remove {
                cleaned.push(c);
            }
        } else {
            cleaned.push(c);
        }
    }
    cleaned
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn the_head_window_controls_eligibility() {
        let third_word_is_vowelled = head_vowel_eligibility("בראשית ברא וַיְהִי");
        let expected = if HEAD_WORD_LIMIT == 2 {
            HeadVowelEligibility::UnvocalizedHead
        } else {
            HeadVowelEligibility::Eligible
        };
        assert_eq!(third_word_is_vowelled, expected);
        assert_eq!(
            head_vowel_eligibility("בְּרֵאשִׁית בָּרָא אָדָם"),
            HeadVowelEligibility::Eligible
        );
        assert_eq!(
            head_vowel_eligibility("בראשית בָּרָא אָדָם"),
            HeadVowelEligibility::Eligible
        );
    }

    #[test]
    fn a_single_word_and_non_hebrew_text_are_distinguished() {
        assert_eq!(
            head_vowel_eligibility("בראשית"),
            HeadVowelEligibility::UnvocalizedHead
        );
        assert_eq!(
            head_vowel_eligibility("שָׁלוֹם"),
            HeadVowelEligibility::Eligible
        );
        assert_eq!(
            head_vowel_eligibility("In the beginning 123"),
            HeadVowelEligibility::NonHebrew
        );
    }

    #[test]
    fn punctuation_maqaf_and_footnote_digits_split_or_join_words() {
        let third_word = head_vowel_eligibility("׃(בראשית)־ברא, וַיְהִי");
        let expected = if HEAD_WORD_LIMIT == 2 {
            HeadVowelEligibility::UnvocalizedHead
        } else {
            HeadVowelEligibility::Eligible
        };
        assert_eq!(third_word, expected);
        assert_eq!(
            head_vowel_eligibility("בָּרָא־בראשית וַיְהִי"),
            HeadVowelEligibility::Eligible
        );
        assert_eq!(
            head_vowel_eligibility("אָב¹ בֵּן"),
            HeadVowelEligibility::Eligible
        );
    }

    #[test]
    fn trope_and_dagesh_are_not_vowels_but_shuruq_is() {
        let third_word = head_vowel_eligibility("בּ֑ר בּ֑ר וַיְהִי");
        let expected = if HEAD_WORD_LIMIT == 2 {
            HeadVowelEligibility::UnvocalizedHead
        } else {
            HeadVowelEligibility::Eligible
        };
        assert_eq!(third_word, expected);
        assert_eq!(
            head_vowel_eligibility("וּ וּ"),
            HeadVowelEligibility::Eligible
        );
        assert_eq!(head_vowel_eligibility("וּ"), HeadVowelEligibility::Eligible);
    }

    #[test]
    fn vowel_threshold_is_exact_and_handles_large_inputs() {
        assert!(enough_vowels(4, 5));
        assert!(!enough_vowels(3, 5));
        assert!(!enough_vowels(0, 0));
        assert!(enough_vowels(u32::MAX - 1, u32::MAX));
    }

    #[test]
    fn words_preserve_and_attach_unicode_whitespace() {
        assert_eq!(
            words(" \u{00a0}אָב\tבג\u{3000}גד\n"),
            vec![" \u{00a0}", "אָב\t", "בג\u{3000}", "גד\n"]
        );
        assert_eq!(words("\u{feff}שלום"), vec!["\u{feff}", "שלום"]);
        assert_eq!(words("א\u{0085}ב"), vec!["א\u{0085}ב"]);
    }

    #[test]
    fn words_split_maqaf_runs_after_the_penultimate_mark() {
        assert_eq!(words("אָב־בֵן־גִּיל"), vec!["אָב־", "בֵן־", "גִּיל"]);
        assert_eq!(words("אב־בן"), vec!["אב־", "בן"]);
    }

    #[test]
    fn words_split_hyphen_runs_after_the_last_ascii_hyphen() {
        assert_eq!(words("alpha-beta-gamma"), vec!["alpha-beta-", "gamma"]);
        assert_eq!(words("a--b"), vec!["a--", "b"]);
        assert_eq!(words("word-"), vec!["word-"]);
    }

    #[test]
    fn words_keep_unicode_byte_boundaries_around_ascii_hyphens() {
        assert_eq!(words("שלום😀-עולם"), vec!["שלום😀-", "עולם"]);
        assert_eq!(words("בֵּית־אָב"), vec!["בֵּית־", "אָב"]);
    }

    #[test]
    fn words_handle_repeated_separators_and_empty_edges() {
        assert_eq!(words("א־־ב"), vec!["א־", "־", "ב"]);
        assert_eq!(words("a-b־c-d־e"), vec!["a-b־", "c-d־", "e"]);
        assert_eq!(words("א   ב"), vec!["א   ", "ב"]);
        assert_eq!(words("   "), vec!["   "]);
        assert_eq!(words("שלום"), vec!["שלום"]);
        assert_eq!(words(""), Vec::<&str>::new());
    }

    #[test]
    fn default_cleanup_applies_marker_rules_in_order() {
        assert_eq!(
            cleanup_default("%%%e%%%a%%%o%%%i%%%L%%%ō%%%u$$$QX"),
            "eaoiēōutzshadōnoi"
        );
        assert_eq!(
            cleanup_default("p'r X'ḳ n'ē n'A 'ṿ ''ḳ '9"),
            "pr adōnoiḳ n'ē n'A ṿ 'ḳ '9"
        );
    }

    #[test]
    fn default_cleanup_preserves_non_applicable_unicode_and_punctuation() {
        assert_eq!(cleanup_default("שלום Ω \t \n 😀"), "שלום Ω \t \n 😀");
        assert_eq!(cleanup_default("'א '😀 'ı 'É 'İ"), "'א '😀 ı É İ");
    }
}
