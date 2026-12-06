"""Read-only Outlook email: notice confirmations, rejections, interview invitations and verification codes."""
from .service import READS, Mail, MailError

__all__ = ["READS", "Mail", "MailError"]
