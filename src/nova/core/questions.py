"""Display contract shared by terminal frontends; GUI uses question_opened data."""


def format_question(question):
    ident = question['id']
    lines = [f"[question {ident}] {question['text']}"]
    for option in question.get('options', []):
        lines.append(f"  {option['id']}. {option['label']}")
    if question.get('options'):
        lines.append(f'Use /choose {ident} OPTION_ID to select one option.')
    lines.append(f'Use /answer {ident} TEXT for free text, /steer TEXT, or /stop.')
    return '\n'.join(lines)
