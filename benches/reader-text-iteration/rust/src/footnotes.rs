struct Tag<'a> {
    name: &'a str,
    closing: bool,
    note_class: Option<&'a str>,
    body: &'a str,
}

fn tag(s: &str) -> Option<Tag<'_>> {
    let (raw, body) = s.strip_prefix('<')?.split_once('>')?;
    let name = raw.trim_start_matches('/').split_whitespace().next()?;
    let note_class = raw.split_once("class=").and_then(|(_, value)| {
        let quote = value.chars().next()?;
        match quote {
            '\'' | '"' => value[1..].split_once(quote).map(|(class, _)| class),
            _ => None,
        }
    });
    Some(Tag {
        name,
        closing: raw.starts_with('/'),
        note_class,
        body,
    })
}

pub(crate) fn marked_pair(raw: &str) -> Option<(&str, &str, &str)> {
    let sup = tag(raw)?;
    if sup.name != "sup" || sup.closing {
        return None;
    }
    let (marker, rest) = sup.body.split_once("</sup>")?;
    let note = tag(rest.trim_start())?;
    if note.closing || !matches!(note.name, "i" | "span") {
        return None;
    }
    let has = |value: Option<&str>, name| {
        value.is_some_and(|classes| classes.split_whitespace().any(|class| class == name))
    };
    if !has(note.note_class, "footnote") {
        return None;
    }
    if marker.trim().is_empty() || marker.len() > 48 {
        return None;
    }
    let mut trailing = note.body;
    let mut depth = 1;
    while let Some(at) = trailing.find('<') {
        let next = tag(&trailing[at..])?;
        if next.name == note.name {
            if next.closing {
                depth -= 1;
            } else {
                depth += 1;
            }
            if depth == 0 {
                let count = note.body.len() - trailing.len() + at;
                return Some((marker, &note.body[..count], next.body));
            }
        }
        trailing = next.body;
    }
    None
}

#[cfg(test)]
mod tests {
    use super::marked_pair;

    #[test]
    fn marked_pair_handles_classes_nested_tags_and_false_positives() {
        assert_eq!(
            marked_pair(
                "<sup class=\"footnote-marker\">45</sup><i class=\"footnote\">Source <i>detail</i>.</i> tail"
            ),
            Some(("45", "Source <i>detail</i>.", " tail"))
        );
        assert_eq!(
            marked_pair("<sup>2</sup><span class='other footnote'>Note <b>body</b>.</span>!"),
            Some(("2", "Note <b>body</b>.", "!"))
        );
        assert!(marked_pair("<sup>45</sup><i>unmarked</i>").is_none());
        assert!(marked_pair("<sup>45</sup><b class='footnote'>wrong tag</b>").is_none());
        assert!(marked_pair("<sup>  </sup><i class='footnote'>empty marker</i>").is_none());
        assert!(marked_pair("<sup>45</sup><i class='footnote'>no closing tag").is_none());
    }
}
