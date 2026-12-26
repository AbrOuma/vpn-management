# Fields that always need the full width of a form
WIDE_FIELDS = {
    'name', 'full_name', 'email', 'ssh_key_file', 'service_account_json', 'post_up', 'post_down', 'public_key',
    'private_key_input', 'notes', 'role', 'password', 'user', 'extra_allowed_ips', 'dns_servers', 'traffic', 'routed_networks',
    'aws_access_key', 'aws_secret_key', 'gcp_project_id',
}


def fieldsets(form, *groups) -> list:
    """
    Group form fields under headings for templates/partials/form_page.html.
    Fields sit in pairs. One without a partner gets the full width, so a form
    never has a hole in it.
    """
    result = []
    for title, hint, names in groups:
        fields, waiting = [form[name] for name in names if name in form.fields], None
        for field in fields:
            field.wide = field.name in WIDE_FIELDS
            if field.wide:
                if waiting:
                    waiting.wide = True
                waiting = None
            else:
                waiting = None if waiting else field
        if waiting:
            waiting.wide = True
        result.append((title, hint, fields))
    return result
