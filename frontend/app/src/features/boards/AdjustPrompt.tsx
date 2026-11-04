/**
 * The Adjust prompt of a board figure: an "Adjust" button beside "Send to
 * project report" opening a popover with one line of text that
 * becomes a chat message naming the figure, its board and its board entry,
 * so the agent redraws the same plot with changed parameters and replaces the
 * entry (lkslab/pypsa-app#495). The agent is the only way to change a figure.
 */
import { useId, useState } from "react";
import { Button } from "@/components/ui/button";
import { Field, FieldLabel } from "@/components/ui/field";
import { Input } from "@/components/ui/input";
import {
  Popover,
  PopoverContent,
  PopoverTrigger,
} from "@/components/ui/popover";
import { ADJUST_PLACEHOLDERS, adjustMessage } from "./board-text";

export function AdjustPrompt({
  title,
  board,
  entryId,
  onSubmit,
}: {
  title: string;
  /** What the board belongs to, by name, as the agent lists it. */
  board: string;
  entryId: string;
  onSubmit: (message: string) => void;
}) {
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  const [placeholder, setPlaceholder] = useState<string>(
    ADJUST_PLACEHOLDERS[0],
  );
  const inputId = useId();

  return (
    <Popover
      open={open}
      onOpenChange={(next) => {
        setOpen(next);
        if (next) {
          setText("");
          setPlaceholder(
            ADJUST_PLACEHOLDERS[
              Math.floor(Math.random() * ADJUST_PLACEHOLDERS.length)
            ],
          );
        }
      }}
    >
      <PopoverTrigger
        render={
          <Button
            variant="outline"
            size="sm"
            title="Ask the assistant for a changed version"
          />
        }
      >
        Adjust
      </PopoverTrigger>
      <PopoverContent align="end" className="w-80">
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            const change = text.trim();
            if (!change) return;
            onSubmit(adjustMessage(title, board, entryId, change));
            setOpen(false);
          }}
        >
          <Field>
            <FieldLabel htmlFor={inputId}>Change this figure</FieldLabel>
            <Input
              id={inputId}
              value={text}
              onChange={(e) => setText(e.target.value)}
              placeholder={placeholder}
              autoFocus
            />
          </Field>
          <div className="flex justify-end">
            <Button type="submit" size="sm" disabled={!text.trim()}>
              Send
            </Button>
          </div>
        </form>
      </PopoverContent>
    </Popover>
  );
}
