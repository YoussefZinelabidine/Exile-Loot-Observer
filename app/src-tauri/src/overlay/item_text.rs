//! "Item text" detection. Must agree with `looksLikeItemText` in `src/lib/overlay/item-text.ts`:
//! the text contains `--------` and its first non-blank line looks like `Key: value`
//! (2 to 40 characters without `:`, `{` or `}` before the first colon, then something other than whitespace).
//! This also matches copies from non-English clients, which the web layer refuses with a message.

/// The whitespace set of JavaScript's `\s` and `String.prototype.trim` (differs slightly from `char::is_whitespace`).
fn is_js_space(c: char) -> bool {
    matches!(
        c,
        '\t' | '\n' | '\u{000B}' | '\u{000C}' | '\r' | ' ' | '\u{00A0}' | '\u{1680}' | '\u{2000}'
            ..='\u{200A}'
                | '\u{2028}'
                | '\u{2029}'
                | '\u{202F}'
                | '\u{205F}'
                | '\u{3000}'
                | '\u{FEFF}'
    )
}

fn js_trim(s: &str) -> &str {
    s.trim_matches(is_js_space)
}

pub fn looks_like_item_text(text: &str) -> bool {
    if !text.contains("--------") {
        return false;
    }
    let first = text
        .split('\n')
        .map(|l| l.strip_suffix('\r').unwrap_or(l))
        .find(|l| !js_trim(l).is_empty())
        .unwrap_or("");
    let first = js_trim(first);
    let Some(colon) = first.find(':') else {
        return false;
    };
    let (key, rest) = (&first[..colon], &first[colon + 1..]);
    // JavaScript counts UTF-16 code units in `{2,40}`.
    let units = key.encode_utf16().count();
    if !(2..=40).contains(&units) || key.contains(['{', '}']) {
        return false;
    }
    // `\s*\S`: after optional whitespace there must be a non-whitespace character.
    !rest.trim_start_matches(is_js_space).is_empty()
}

#[cfg(test)]
mod tests {
    use super::looks_like_item_text;

    #[test]
    fn english_item() {
        let t = "Item Class: Rings\r\nRarity: Rare\r\nDoom Loop\r\nIron Ring\r\n--------\r\nItem Level: 80\r\n";
        assert!(looks_like_item_text(t));
        assert!(looks_like_item_text(&t.replace("\r\n", "\n")));
    }

    #[test]
    fn non_english_item_matches_too() {
        let t = "Gegenstandsklasse: Ringe\nSeltenheit: Selten\nSchicksalsring\nEisenring\n--------\nGegenstandsstufe: 80\n";
        assert!(looks_like_item_text(t));
        let ru = "Класс предмета: Кольца\nРедкость: Редкий\n--------\nУровень предмета: 80\n";
        assert!(looks_like_item_text(ru));
        let zh = "物品类别: 戒指\n稀有度: 稀有\n--------\n物品等级: 80\n";
        assert!(looks_like_item_text(zh));
    }

    #[test]
    fn leading_blank_lines_are_skipped() {
        assert!(looks_like_item_text(
            "\n  \r\nItem Class: Rings\n--------\nx"
        ));
    }

    #[test]
    fn plain_text_is_not_an_item() {
        assert!(!looks_like_item_text(""));
        assert!(!looks_like_item_text("hello world"));
        assert!(!looks_like_item_text("Item Class: Rings\nno separator"));
        assert!(!looks_like_item_text("just a sentence\n--------\nmore"));
        assert!(!looks_like_item_text("--------\nItem Class: Rings"));
    }

    #[test]
    fn header_shape_is_checked() {
        assert!(!looks_like_item_text("A: b\n--------")); // key too short
        assert!(looks_like_item_text("AB: b\n--------"));
        assert!(!looks_like_item_text(&format!(
            "{}: b\n--------",
            "k".repeat(41)
        )));
        assert!(looks_like_item_text(&format!(
            "{}: b\n--------",
            "k".repeat(40)
        )));
        assert!(!looks_like_item_text("Item Class:\n--------")); // nothing after the colon
        assert!(!looks_like_item_text("Item Class:   \n--------"));
        assert!(!looks_like_item_text("{Item}: x\n--------"));
        assert!(!looks_like_item_text("Item {Class}: x\n--------"));
    }
}
