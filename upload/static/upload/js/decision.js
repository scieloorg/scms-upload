(() => {
    const CORRECTION = 'pending-correction';
    const PRODUCTION = 'ready-to-publish';
    const PUBLICATION = new Set(['ready-to-preview', PRODUCTION]);

    class DecisionController extends window.StimulusModule.Controller {
        static targets = ['action', 'corrections', 'comment', 'publication', 'criticalApprovalReason'];

        connect() {
            this.refresh();
        }

        refresh() {
            const action = this.actionTarget.value;

            this.setVisible(this.correctionsTarget, action === CORRECTION);
            this.setVisible(this.commentTarget, Boolean(action));
            this.setVisible(this.publicationTarget, PUBLICATION.has(action));

            const exceptional = this.hasCriticalApprovalReasonTarget && action === PRODUCTION;
            if (this.hasCriticalApprovalReasonTarget) {
                this.setVisible(this.criticalApprovalReasonTarget, exceptional);
                this.criticalApprovalReasonTarget.querySelector('select').required = exceptional;
            }

            this.correctionsTarget.querySelector('select').required = action === CORRECTION;
            this.commentTarget.querySelector('textarea').required = action === CORRECTION || exceptional;
        }

        setVisible(panel, visible) {
            panel.hidden = !visible;
            panel.querySelectorAll('input, select, textarea, button').forEach((field) => {
                field.disabled = !visible;
            });
        }
    }

    window.wagtail.app.register('upload-decision', DecisionController);
})();
